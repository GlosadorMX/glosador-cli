"""Puente HTTP / Sidecar de webhook entre un CRM propio y el motor determinista Glosador Compliance."""

from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse
import urllib.request

from pydantic import ValidationError

from lex_core.crm_adapters import CRM_FORMATS, normalize_crm_payload
from lex_core.crm_audit import evaluate_crm_batch
from lex_core.models import PolicyStance, Rulepack
from lex_core.rulepack import RulepackStaleError

_MAX_BODY_BYTES = 2 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Garantiza enlace exclusivo a loopback salvo modo sidecar autenticado."""
    return host.strip().lower() in _LOOPBACK_HOSTS


def _extract_presented_token(headers: Any) -> str:
    auth = str(headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return str(headers.get("X-Glosador-Webhook-Token") or "").strip()


def _validate_legal_webhook_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    is_local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme == "https" and parsed.netloc:
        return cleaned
    if parsed.scheme == "http" and is_local and parsed.netloc:
        return cleaned
    raise ValueError(
        "legal_webhook_url debe usar https:// (o http://127.0.0.1 en pruebas locales)."
    )


def dispatch_legal_alert(
    url: str,
    alert_payload: dict[str, Any],
    *,
    secret: str | None = None,
    timeout: float = 5.0,
) -> bool:
    """Envia alerta reservada de Cumplimiento sin PII de Ventas al canal privado de Legal."""
    raw = json.dumps(alert_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "Glosador-CRM-Sidecar/0.3",
    }
    if secret and secret.strip():
        sig = hmac.new(secret.strip().encode("utf-8"), raw, hashlib.sha256).hexdigest()
        headers["X-Glosador-Signature-256"] = f"sha256={sig}"

    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def create_crm_http_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    rp: Rulepack,
    watchlists: dict[str, Any],
    stance: PolicyStance = "conservadora",
    threshold: float = 0.78,
    checks_enabled: Sequence[str] | None = None,
    internal_alert_pct: int = 100,
    default_activity: str = "compraventa_desarrollo",
    profile_name: str | None = None,
    rulepack_meta: dict[str, Any] | None = None,
    allow_private_bind: bool = False,
    webhook_token: str | None = None,
    legal_webhook_url: str | None = None,
    legal_webhook_secret: str | None = None,
) -> ThreadingHTTPServer:
    """Construye un servidor HTTP de webhook para evaluar apartados/lotes CRM."""
    clean_host = host.strip()
    clean_token = (webhook_token or "").strip()
    loopback = is_loopback_host(clean_host)

    if not loopback:
        if not allow_private_bind:
            raise ValueError(
                "Por privacidad (LFPDPPP / 0 PII fuera del perimetro), crm-serve solo escucha en loopback "
                "(127.0.0.1/localhost). Para sidecar privado usa --allow-private-bind con --webhook-token."
            )
        if not clean_token:
            raise ValueError(
                "Para escuchar fuera de loopback (--allow-private-bind) es obligatorio definir --webhook-token "
                "o GLOSADOR_CRM_WEBHOOK_TOKEN."
            )

    clean_legal_url = _validate_legal_webhook_url(legal_webhook_url) if (legal_webhook_url or "").strip() else ""
    meta = rulepack_meta or {}
    active_checks = list(checks_enabled or ("pld_tx", "fiscal", "screening", "bc", "nom247", "privacidad"))

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not clean_token:
                return True
            presented = _extract_presented_token(self.headers)
            if not presented:
                return False
            return hmac.compare_digest(presented.encode("utf-8"), clean_token.encode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Allow", "GET, POST, OPTIONS")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/v1/health":
                self._send_json(404, {"ok": False, "code": "NOT_FOUND", "error": "Ruta no encontrada."})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "glosador-crm-bridge",
                    "loopback_only": loopback,
                    "auth_required": bool(clean_token),
                    "legal_webhook_configured": bool(clean_legal_url),
                    "profile": profile_name,
                    "rulepack_version": rp.version,
                    "domain": meta.get("domain", "inmobiliario-mx"),
                    "vigencia_inicio": rp.vigencia_inicio.isoformat(),
                    "vigencia_fin": rp.vigencia_fin.isoformat(),
                    "stance": stance,
                    "checks_enabled": active_checks,
                    "crm_formats": list(CRM_FORMATS),
                },
            )

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/v1/crm/evaluate":
                self._send_json(404, {"ok": False, "code": "NOT_FOUND", "error": "Ruta no encontrada."})
                return

            if not self._check_auth():
                self._send_json(
                    401,
                    {
                        "ok": False,
                        "code": "UNAUTHORIZED",
                        "error": "Token de webhook invalido o ausente (Authorization: Bearer <token>).",
                    },
                )
                return

            try:
                content_length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"ok": False, "code": "INVALID_INPUT", "error": "Content-Length invalido."})
                return

            if content_length <= 0:
                self._send_json(400, {"ok": False, "code": "INVALID_INPUT", "error": "Cuerpo vacio."})
                return
            if content_length > _MAX_BODY_BYTES:
                self._send_json(413, {"ok": False, "code": "PAYLOAD_TOO_LARGE", "error": "Limite maximo 2 MB."})
                return

            raw_bytes = self.rfile.read(content_length)
            raw_text = raw_bytes.decode("utf-8", errors="replace")

            qs = parse_qs(parsed.query)
            req_format = (qs.get("crm_format") or ["auto"])[0]
            mode = (qs.get("mode") or ["full"])[0]
            ctype = (self.headers.get("Content-Type") or "").lower()

            try:
                if "text/csv" in ctype:
                    crm_data, detected_fmt = normalize_crm_payload(
                        raw_text,
                        crm_format="csv" if req_format == "auto" else req_format,
                        default_activity=default_activity,
                    )
                else:
                    body_obj = json.loads(raw_text)
                    if isinstance(body_obj, dict) and "payload" in body_obj and "crm_format" in body_obj:
                        req_format = str(body_obj.get("crm_format") or req_format)
                        body_obj = body_obj["payload"]
                    crm_data, detected_fmt = normalize_crm_payload(
                        body_obj, crm_format=req_format, default_activity=default_activity
                    )

                result = evaluate_crm_batch(
                    crm_data,
                    rp,
                    watchlists,
                    stance=stance,
                    threshold=threshold,
                    checks_enabled=active_checks,
                    internal_alert_pct=internal_alert_pct,
                    profile_name=profile_name,
                    crm_format_used=detected_fmt,
                )
            except RulepackStaleError as exc:
                self._send_json(422, {"ok": False, "code": "RULEPACK_STALE", "error": str(exc)})
                return
            except (ValueError, KeyError, TypeError, ValidationError, json.JSONDecodeError) as exc:
                self._send_json(400, {"ok": False, "code": "INVALID_INPUT", "error": str(exc)})
                return

            legal_alerts_sent = 0
            if clean_legal_url:
                for full_item in result["items"]:
                    if full_item["sev"] in {"WARN", "BLOCK"}:
                        patch = full_item["crm_patch"]
                        alert_doc = {
                            "schema_version": "glosador.compliance_alert.v1",
                            "profile": patch["glosador_profile"],
                            "rulepack_version": patch["glosador_rulepack_version"],
                            "external_id": full_item["id"],
                            "audit_id": patch["glosador_audit_id"],
                            "gate_status": patch["glosador_gate_status"],
                            "sev": full_item["sev"],
                            "checked_at": patch["glosador_checked_at"],
                            "hso": True,
                            "compliance_channel": full_item["compliance_channel"],
                        }
                        if dispatch_legal_alert(
                            clean_legal_url,
                            alert_doc,
                            secret=legal_webhook_secret,
                        ):
                            legal_alerts_sent += 1

            if mode == "crm_only":
                items_out = [
                    {
                        "id": item["id"],
                        "public_gate": item["public_gate"],
                        "crm_patch": item["crm_patch"],
                    }
                    for item in result["items"]
                ]
                result = {
                    "ok": result["ok"],
                    "code": result["code"],
                    "sev": result["sev"],
                    "total": result["total"],
                    "blocked": result["blocked"],
                    "warnings": result["warnings"],
                    "clean": result["clean"],
                    "rp": result["rp"],
                    "profile": result["profile"],
                    "crm_format": result["crm_format"],
                    "hso": result["hso"],
                    "items": items_out,
                }

            if len(result["items"]) == 1:
                result["crm_patch"] = result["items"][0]["crm_patch"]
            if clean_legal_url:
                result["legal_alerts_sent"] = legal_alerts_sent

            self._send_json(200, result)

    return ThreadingHTTPServer((clean_host, port), _Handler)
