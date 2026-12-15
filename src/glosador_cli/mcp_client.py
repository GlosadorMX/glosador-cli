"""Cliente MCP Streamable HTTP para Glosador (importado solo bajo demanda)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from glosador_cli import __version__

DEFAULT_MCP_URL = "https://mcp.glosador.com.mx/mcp"
DEFAULT_MCP_TIMEOUT = 30.0
BATCH_MCP_TIMEOUT = 45.0
PROTOCOL_VERSION = "2025-06-18"
_REDACT_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")

_AUTH_STATUSES = frozenset(
    {
        "daily_quota_exceeded",
        "burst_limited",
        "rate_limited",
        "unresolved_rate_limited",
        "scope_insufficient",
        "insufficient_scope",
        "plan_required",
        "upgrade_required",
        "unauthorized",
        "forbidden",
    }
)
_TRANSIENT_STATUSES = frozenset(
    {
        "upstream_error",
        "query_timeout",
        "service_updating",
        "unresolved_timeout",
        "unresolved_service",
    }
)
_SERVER_ERROR_STATUSES = _TRANSIENT_STATUSES | {"error"}


def _resolve_timeout(timeout: float | None) -> float:
    if timeout is not None:
        return timeout
    raw = os.getenv("GLOSADOR_MCP_TIMEOUT", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_MCP_TIMEOUT


def _read_dotenv_key(env_var: str = "GLOSADOR_API_KEY") -> str:
    if os.getenv("GLOSADOR_NO_DOTENV") == "1":
        return ""
    env_file = Path.cwd() / ".env"
    if not env_file.is_file():
        return ""
    for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == env_var:
            return v.strip().strip('"').strip("'")
    return ""


class AuthError(Exception):
    """Fallo de autenticacion, scope o cuota de plan en Glosador (ExitCode 5)."""


class SourceUnverifiableError(Exception):
    """Fuente no verificable, error de red/timeout o unidad no citable (ExitCode 6)."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def _redact(text: str) -> str:
    return _REDACT_RE.sub(r"\1[REDACTED]", text)


def _omit_empty(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v is not None and v != ""}


def _parse_mcp_body(response: httpx.Response) -> dict[str, Any]:
    ctype = response.headers.get("content-type", "").lower()
    raw_text = response.text
    if "text/event-stream" in ctype or raw_text.lstrip().startswith(("event:", "data:")):
        last_obj: dict[str, Any] | None = None
        for line in raw_text.splitlines():
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if not chunk or chunk == "[DONE]":
                continue
            try:
                parsed = json.loads(chunk)
                if isinstance(parsed, dict):
                    last_obj = parsed
            except json.JSONDecodeError:
                continue
        if last_obj is not None:
            return last_obj
        raise SourceUnverifiableError("Respuesta SSE sin objeto JSON valido")

    try:
        parsed = response.json()
    except ValueError as exc:
        raise SourceUnverifiableError("Respuesta MCP no es JSON valido") from exc
    if not isinstance(parsed, dict):
        raise SourceUnverifiableError("Respuesta MCP inesperada")
    return parsed


def _looks_like_auth_or_quota(status: str, msg: str) -> bool:
    if status in _AUTH_STATUSES:
        return True
    low = msg.casefold()
    return any(
        tok in low
        for tok in (
            "mcp.write",
            "insufficient_scope",
            "scope_insufficient",
            "daily_quota_exceeded",
            "quota exceeded",
            "cuota diaria",
            "plan requerido",
            "requiere plan",
            "requires tier",
            "unauthorized",
            "forbidden",
        )
    )


def _unwrap_tool_result(message: dict[str, Any]) -> dict[str, Any]:
    if isinstance(message.get("error"), dict):
        err_msg = str(message["error"].get("message") or message["error"])
        raise SourceUnverifiableError(_redact(err_msg))
    result = message.get("result")
    if not isinstance(result, dict):
        raise SourceUnverifiableError("Respuesta JSON-RPC sin bloque result")

    payload: dict[str, Any] | None = None
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        payload = structured
    else:
        for block in result.get("content") or []:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                try:
                    candidate = json.loads(block["text"])
                    if isinstance(candidate, dict):
                        payload = candidate
                except json.JSONDecodeError:
                    continue

    if payload is None:
        raise SourceUnverifiableError("Tool MCP no devolvio contenido JSON estructurado")

    while isinstance(payload.get("result"), str):
        try:
            nested = json.loads(payload["result"])
        except json.JSONDecodeError:
            break
        if not isinstance(nested, dict):
            break
        payload = nested

    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    status = str(payload.get("status") or meta.get("status") or "").strip().casefold()
    err_detail = str(
        payload.get("error") or payload.get("message") or meta.get("message") or "Error en tool MCP"
    )
    if _looks_like_auth_or_quota(status, err_detail if (result.get("isError") or status) else ""):
        raise AuthError(_redact(err_detail))
    if result.get("isError") or status in _SERVER_ERROR_STATUSES:
        raise SourceUnverifiableError(
            _redact(err_detail),
            transient=status in _TRANSIENT_STATUSES,
        )
    return payload


_BLOAT_KEYS = frozenset({"embedding_v1", "search_vector", "rubro_vector", "raw_json"})


def prune_server_bloat(value: Any) -> Any:
    """Elimina recursivamente vectores y raw_json preservando el contrato Tlacuilo."""
    if isinstance(value, list):
        return [prune_server_bloat(item) for item in value]
    if isinstance(value, dict):
        return {
            k: prune_server_bloat(v)
            for k, v in value.items()
            if k not in _BLOAT_KEYS
        }
    return value


class GlosadorMcpClient:
    """Cliente ligero MCP Streamable HTTP sobre httpx."""

    def __init__(
        self,
        api_key: str | None = None,
        endpoint: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
        *,
        api_key_env: str = "GLOSADOR_API_KEY",
        profile_name: str | None = None,
    ) -> None:
        self._explicit_api_key = api_key is not None
        self._api_key_env = api_key_env
        self._profile_name = profile_name
        self._transport = transport
        self._refreshed_after_401 = False
        if api_key is not None:
            key = api_key.strip()
        else:
            key = (os.getenv(api_key_env, "").strip() or _read_dotenv_key(api_key_env)).strip()
            self._uses_oauth = not bool(key)
            if not key:
                from glosador_cli.auth import resolve_oauth_bearer

                key = (resolve_oauth_bearer(profile_name, transport=transport) or "").strip()
        if api_key is not None:
            self._uses_oauth = False
        if not key:
            raise AuthError(
                f"{api_key_env} no definida ni hay sesion OAuth activa (ejecuta 'glosador auth login')."
            )
        self.api_key = key
        self.endpoint = (
            endpoint or os.getenv("GLOSADOR_MCP_URL") or DEFAULT_MCP_URL
        ).strip()
        self.session_id: str | None = None
        self._initialized = False
        self._request_id = 0
        self._client = httpx.Client(timeout=_resolve_timeout(timeout), transport=transport)

    def _try_refresh_oauth_401(self) -> bool:
        if not self._uses_oauth or self._refreshed_after_401:
            return False
        self._refreshed_after_401 = True
        from glosador_cli.auth import load_oauth_session, refresh_oauth_session

        sess = load_oauth_session(profile_name=self._profile_name)
        if sess is None or not sess.refresh_token:
            return False
        try:
            updated = refresh_oauth_session(
                sess, profile_name=self._profile_name, transport=self._transport
            )
        except Exception:
            return False
        self.api_key = updated.access_token
        return True

    def __enter__(self) -> GlosadorMcpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _post(self, body: dict[str, Any], *, notification: bool = False) -> dict[str, Any]:
        for _ in range(2):
            headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "MCP-Protocol-Version": PROTOCOL_VERSION,
            }
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id

            try:
                resp = self._client.post(self.endpoint, json=body, headers=headers)
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                raise SourceUnverifiableError(_redact(f"Error de red/timeout MCP: {exc}"), transient=True) from exc
            except httpx.HTTPError as exc:
                raise SourceUnverifiableError(_redact(f"Error de red MCP: {exc}")) from exc

            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if sid:
                self.session_id = sid

            if resp.status_code == 401 and self._try_refresh_oauth_401():
                continue
            if resp.status_code in (401, 403):
                raise AuthError(_redact(f"Acceso denegado en Glosador (HTTP {resp.status_code})."))
            break
        if resp.status_code == 429:
            raise AuthError(_redact("Limite de tasa o cuota excedido en Glosador (HTTP 429)."))
        if resp.status_code in (502, 503, 504):
            raise SourceUnverifiableError(
                _redact(f"Servidor MCP temporalmente no disponible (HTTP {resp.status_code})."),
                transient=True,
            )
        if resp.status_code >= 400:
            raise SourceUnverifiableError(
                _redact(f"Error en servidor MCP (HTTP {resp.status_code}).")
            )
        if notification:
            return {}
        return _parse_mcp_body(resp)

    def initialize(self) -> None:
        self._request_id += 1
        msg = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._request_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "glosador-cli", "version": __version__},
                },
            }
        )
        if isinstance(msg.get("error"), dict):
            raise SourceUnverifiableError(_redact(str(msg["error"])))
        self._post(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            notification=True,
        )
        self._initialized = True

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        read_only: bool = True,
        retries: int = 1,
        retry_delay: float = 0.4,
    ) -> dict[str, Any]:
        attempts = (1 + max(retries, 0)) if read_only else 1
        for attempt in range(attempts):
            try:
                if not self._initialized:
                    self.initialize()
                self._request_id += 1
                msg = self._post(
                    {
                        "jsonrpc": "2.0",
                        "id": self._request_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": _omit_empty(arguments)},
                    }
                )
                return _unwrap_tool_result(msg)
            except SourceUnverifiableError as exc:
                if read_only and exc.transient and attempt + 1 < attempts:
                    if retry_delay > 0:
                        time.sleep(retry_delay)
                    continue
                raise
        raise SourceUnverifiableError("Fallo inesperado tras reintentos MCP.")


def _unwrap_data(raw: dict[str, Any]) -> dict[str, Any]:
    data = raw.get("data")
    return data if isinstance(data, dict) else raw


def normalize_ley_buscar(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce la respuesta de ley_buscar a campos esenciales para agentes."""
    data = _unwrap_data(raw)
    docs = data.get("documents") or data.get("results") or []
    items = [
        {
            "doc": d.get("id"),
            "nom": d.get("nombre") or d.get("title"),
            "tipo": d.get("tipo"),
            "vig": d.get("vigencia_status"),
            "dof": d.get("ultima_reforma"),
            "arts": d.get("total_articulos"),
            "url": d.get("glosador_url"),
        }
        for d in docs
        if isinstance(d, dict)
    ]
    return {"ok": True, "total": data.get("total", len(items)), "items": items}


def normalize_ley_leer(raw: dict[str, Any]) -> dict[str, Any]:
    """Extrae texto citable y metadatos minimos de ley_leer."""
    d = _unwrap_data(raw)
    if d.get("citable") is False:
        raise SourceUnverifiableError("Unidad marcada como no citable por Glosador.")
    texto = d.get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise SourceUnverifiableError("Glosador no devolvio texto verificable para el articulo.")
    out: dict[str, Any] = {
        "ok": True,
        "doc": d.get("documento_id") or d.get("doc_id_canonico") or d.get("id"),
        "art": d.get("articulo"),
        "dof": d.get("dof_ultima_reforma"),
        "citable": bool(d.get("citable", True)),
        "url": d.get("glosador_url") or d.get("authority_url"),
        "txt": texto,
    }
    if d.get("matched_subsection"):
        out["sub"] = d["matched_subsection"]
    if d.get("extracto"):
        out["extracto"] = d["extracto"]
    return out


_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: Any) -> str:
    return _TAG_RE.sub("", str(text or "")).strip()


def _parse_materia(val: Any) -> Any:
    if isinstance(val, str):
        stripped = val.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return parsed
            except json.JSONDecodeError:
                pass
    return val


def normalize_ley_estructura(raw: dict[str, Any]) -> dict[str, Any]:
    """Compacta la estructura completa de una ley evitando volcar ~119 KB."""
    d = _unwrap_data(raw)
    if d.get("citable") is False:
        raise SourceUnverifiableError("Instrumento marcado como no citable por Glosador.")
    sections = d.get("sections") if isinstance(d.get("sections"), list) else []
    doc_id = d.get("documento_id") or d.get("doc_id_canonico") or d.get("id")
    if not doc_id and not sections:
        raise SourceUnverifiableError("Glosador no devolvio estructura verificable para el documento.")
    items: list[dict[str, Any]] = []
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        items.append(
            _omit_empty(
                {
                    "id": sec.get("id") or sec.get("section_id"),
                    "tipo": sec.get("tipo") or sec.get("kind"),
                    "titulo": sec.get("titulo") or sec.get("nombre") or sec.get("title") or sec.get("value"),
                    "rango": sec.get("rango") or sec.get("range"),
                    "arts": sec.get("total_articulos") or sec.get("articulos_count"),
                }
            )
        )
    return {
        "ok": True,
        "doc": doc_id,
        "nom": d.get("documento") or d.get("nombre") or d.get("title"),
        "tipo": d.get("tipo"),
        "dof": d.get("ultima_reforma") or d.get("dof_ultima_reforma"),
        "arts": d.get("total_articulos"),
        "transitorios": d.get("total_transitorios"),
        "citable": bool(d.get("citable", True)),
        "url": d.get("authority_url") or d.get("glosador_url"),
        "total_sections": len(items),
        "items": items,
    }


def normalize_ley_leer_batch(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza resultados parciales de ley_leer_batch sin abortar por fallos individuales."""
    results = raw.get("results") if isinstance(raw.get("results"), list) else []
    items: list[dict[str, Any]] = []
    exitosas = 0
    fallidas = 0
    for idx, entry in enumerate(results):
        if not isinstance(entry, dict):
            continue
        consulta = entry.get("consulta") if isinstance(entry.get("consulta"), dict) else {}
        if not entry.get("ok"):
            fallidas += 1
            items.append(
                {
                    "index": entry.get("index", idx),
                    "ok": False,
                    "consulta": consulta,
                    "error": str(entry.get("error") or "Error en unidad"),
                }
            )
            continue
        inner = entry.get("resultado") if isinstance(entry.get("resultado"), dict) else {}
        try:
            norm = normalize_ley_leer(inner)
            exitosas += 1
            items.append({"index": entry.get("index", idx), "consulta": consulta, **norm})
        except SourceUnverifiableError as exc:
            fallidas += 1
            items.append(
                {
                    "index": entry.get("index", idx),
                    "ok": False,
                    "consulta": consulta,
                    "error": str(exc),
                }
            )

    return {
        "ok": exitosas > 0 or len(items) == 0,
        "total": raw.get("total", len(items)),
        "exitosas": raw.get("exitosas", exitosas),
        "fallidas": raw.get("fallidas", fallidas),
        "complete": raw.get("complete", fallidas == 0),
        "items": items,
    }


def normalize_dof_consultar(raw: dict[str, Any]) -> dict[str, Any]:
    """Reduce resultados de busqueda o publicacion individual del DOF."""
    d = _unwrap_data(raw)
    results = d.get("results")
    if isinstance(results, list):
        items = [
            {
                "id": r.get("public_id") or str(r.get("id")),
                "fecha": r.get("fecha"),
                "tipo": r.get("tipo"),
                "ent": r.get("entity"),
                "title": r.get("title"),
                "url": r.get("glosador_url"),
            }
            for r in results
            if isinstance(r, dict)
        ]
        out: dict[str, Any] = {"ok": True, "total": d.get("total", len(items)), "items": items}
        if "truncated" in d:
            out["truncated"] = bool(d["truncated"])
        return out

    texto = d.get("texto") or d.get("content") or d.get("extracto")
    if not texto and not d.get("public_id") and not d.get("id"):
        raise SourceUnverifiableError("Respuesta DOF sin resultados ni publicacion verificable.")
    out = {
        "ok": True,
        "id": d.get("public_id") or str(d.get("id") or ""),
        "fecha": d.get("fecha"),
        "title": d.get("title") or d.get("titulo"),
        "ent": d.get("entity") or d.get("entidad"),
        "url": d.get("glosador_url") or d.get("authority_url"),
    }
    if texto:
        out["txt"] = texto
    return out


def normalize_dof_consultar_batch(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza resultados en lote de dof_consultar(consultas=...)."""
    d = _unwrap_data(raw)
    results = d.get("results") if isinstance(d.get("results"), list) else (
        raw.get("results") if isinstance(raw.get("results"), list) else []
    )
    items: list[dict[str, Any]] = []
    exitosas = 0
    fallidas = 0
    for idx, entry in enumerate(results):
        if not isinstance(entry, dict):
            continue
        consulta = entry.get("consulta") if isinstance(entry.get("consulta"), dict) else {}
        if not entry.get("ok"):
            fallidas += 1
            items.append(
                {
                    "index": entry.get("index", idx),
                    "ok": False,
                    "consulta": consulta,
                    "error": str(entry.get("error") or "Error en consulta DOF"),
                }
            )
            continue
        inner = entry.get("resultado") if isinstance(entry.get("resultado"), dict) else {}
        try:
            norm = normalize_dof_consultar(inner)
            exitosas += 1
            items.append({"index": entry.get("index", idx), "consulta": consulta, **norm})
        except SourceUnverifiableError as exc:
            fallidas += 1
            items.append(
                {
                    "index": entry.get("index", idx),
                    "ok": False,
                    "consulta": consulta,
                    "error": str(exc),
                }
            )
    return {
        "ok": exitosas > 0 or len(items) == 0,
        "total": d.get("total", raw.get("total", len(items))),
        "exitosas": d.get("exitosas", raw.get("exitosas", exitosas)),
        "fallidas": d.get("fallidas", raw.get("fallidas", fallidas)),
        "items": items,
    }


def normalize_jurisprudencia_consultar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza busqueda o lectura de tesis SJF podando vectores/raw_json."""
    d = _unwrap_data(raw)
    results = d.get("results")
    if isinstance(results, list):
        items = [
            _omit_empty(
                {
                    "registro": r.get("registro_digital") or r.get("id"),
                    "clave": r.get("clave"),
                    "tipo": r.get("tipo"),
                    "rubro": r.get("rubro"),
                    "materia": _parse_materia(r.get("materia")),
                    "epoca": r.get("epoca"),
                    "instancia": r.get("instancia"),
                    "fecha": r.get("fecha_publicacion"),
                    "snippet": _strip_html(r.get("snippet")),
                    "citable": r.get("citable"),
                    "url": r.get("glosador_url") or r.get("authority_url"),
                }
            )
            for r in results
            if isinstance(r, dict)
        ]
        out: dict[str, Any] = {
            "ok": True,
            "total": d.get("total", len(items)),
            "match_total": d.get("match_total"),
            "truncated": bool(d.get("truncated", False)),
            "epoca_default": d.get("epoca_default"),
            "items": items,
        }
        if d.get("truncated") and d.get("nota_truncado"):
            out["nota_truncado"] = str(d["nota_truncado"]).replace("max_resultados", "--limit")
        return _omit_empty(out)

    if d.get("citable") is False:
        raise SourceUnverifiableError("Tesis marcada como no citable por Glosador.")
    texto = d.get("texto") or ""
    rubro = d.get("rubro") or ""
    if not str(texto).strip() and not str(rubro).strip():
        raise SourceUnverifiableError("Glosador no devolvio tesis verificable.")
    return _omit_empty(
        {
            "ok": True,
            "registro": d.get("registro_digital") or d.get("id"),
            "clave": d.get("clave"),
            "tipo": d.get("tipo"),
            "rubro": rubro,
            "subtitulo": d.get("subtitulo"),
            "materia": _parse_materia(d.get("materia")),
            "epoca": d.get("epoca"),
            "instancia": d.get("instancia"),
            "organo": d.get("organo_jurisdiccional"),
            "circuito": d.get("circuito"),
            "fuente": d.get("fuente"),
            "fecha": d.get("fecha_publicacion"),
            "citable": bool(d.get("citable", True)),
            "url": d.get("glosador_url") or d.get("authority_url"),
            "txt": texto,
            "precedentes": d.get("precedentes"),
        }
    )


def normalize_biblioteca_consultar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza vistas de lectura de la biblioteca privada."""
    d = _unwrap_data(raw)
    recurso = d.get("recurso")
    if isinstance(d.get("carpetas"), list):
        items = [
            _omit_empty(
                {
                    "id": c.get("id"),
                    "parent_id": c.get("parent_id"),
                    "nombre": c.get("nombre"),
                    "tipo": c.get("tipo"),
                    "icono": c.get("icono"),
                    "descripcion": c.get("descripcion"),
                    "contenido": c.get("contenido"),
                }
            )
            for c in d["carpetas"]
            if isinstance(c, dict)
        ]
        return {"ok": True, "recurso": recurso or "carpetas", "total": len(items), "items": items}
    if isinstance(d.get("documentos"), list):
        out: dict[str, Any] = {
            "ok": True,
            "recurso": recurso or "carpeta",
            "carpeta": d.get("carpeta"),
            "total": d.get("total", len(d["documentos"])),
            "items": d["documentos"],
        }
        if isinstance(d.get("notas"), list):
            out["notas"] = d["notas"]
        return _omit_empty(out)
    if isinstance(d.get("notas"), list):
        return {
            "ok": True,
            "recurso": recurso or "notas",
            "total": d.get("total", len(d["notas"])),
            "items": d["notas"],
        }
    if isinstance(d.get("fundamentos"), list):
        return {
            "ok": True,
            "recurso": recurso or "vigencia",
            "total": d.get("total", len(d["fundamentos"])),
            "items": d["fundamentos"],
        }
    return {"ok": True, **d}


def normalize_biblioteca_gestionar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza el resultado de escritura o dry_run en biblioteca_gestionar."""
    return {"ok": True, **_unwrap_data(raw)}


def normalize_radar_consultar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza reglas y coincidencias de Radar Legal."""
    d = _unwrap_data(raw)
    rules = [
        _omit_empty(
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "is_active": bool(r.get("is_active", 1)),
                "priority": r.get("priority"),
                "keyword": r.get("keyword_filter"),
                "entity": r.get("entity_filter"),
                "tipo": r.get("tipo_filter"),
                "seccion": r.get("seccion_filter"),
            }
        )
        for r in (d.get("rules") or [])
        if isinstance(r, dict)
    ]
    matches = list(d.get("matches") or [])
    return {
        "ok": True,
        "unread_count": d.get("unread_count", 0),
        "rules_count": len(rules),
        "rules": rules,
        "total": len(matches),
        "items": matches,
    }


def normalize_radar_gestionar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza confirmacion de radar_gestionar."""
    return {"ok": True, **_unwrap_data(raw)}


def normalize_cuenta_planes(raw: dict[str, Any]) -> dict[str, Any]:
    """Compacta la lista de planes disponibles en Glosador."""
    d = _unwrap_data(raw)
    plans = [
        _omit_empty(
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "price_mxn": p.get("price_mxn"),
                "consultas_per_period": p.get("consultas_per_period"),
                "quota_period": p.get("quota_period"),
                "calls_per_consulta": p.get("calls_per_consulta"),
                "plans_url": p.get("plans_url"),
            }
        )
        for p in (d.get("plans") or [])
        if isinstance(p, dict)
    ]
    return _omit_empty(
        {
            "ok": True,
            "currency": d.get("currency"),
            "tax_included": d.get("tax_included"),
            "plans_url": d.get("plans_url"),
            "total": len(plans),
            "items": plans,
        }
    )


def normalize_feedback(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza la confirmacion de feedback."""
    return {"ok": True, **_unwrap_data(raw)}


def normalize_revision_kyc(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza respuesta individual o en lote de revision_kyc."""
    d = _unwrap_data(raw)
    if "error" in d and "severidad" not in d:
        raise SourceUnverifiableError(str(d["error"]))
    return {"ok": bool(d.get("ok", True)), **d}

