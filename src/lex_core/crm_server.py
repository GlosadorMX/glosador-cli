"""Puente HTTP local (loopback-only) entre un CRM y el motor determinista Glosador Compliance."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse

from pydantic import ValidationError

from lex_core.crm_adapters import CRM_FORMATS, normalize_crm_payload
from lex_core.crm_audit import evaluate_crm_batch
from lex_core.models import PolicyStance, Rulepack
from lex_core.rulepack import RulepackStaleError

_MAX_BODY_BYTES = 2 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Garantiza enlace exclusivo a loopback para no exponer PII en red."""
    return host.strip().lower() in _LOOPBACK_HOSTS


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
) -> ThreadingHTTPServer:
    """Construye un servidor HTTP local (sin httpx ni red saliente) para evaluar lotes CRM."""
    clean_host = host.strip()
    if not is_loopback_host(clean_host):
        raise ValueError(
            "Por privacidad (LFPDPPP / 0 PII fuera del perimetro), crm-serve solo escucha en loopback (127.0.0.1/localhost)."
        )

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
                    "loopback_only": True,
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

            if mode == "crm_only":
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
                    "items": [
                        {
                            "id": item["id"],
                            "public_gate": item["public_gate"],
                            "crm_patch": item["crm_patch"],
                        }
                        for item in result["items"]
                    ],
                }

            self._send_json(200, result)

    return ThreadingHTTPServer((clean_host, port), _Handler)
