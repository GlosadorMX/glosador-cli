"""Cliente MCP Streamable HTTP para Glosador (importado solo bajo demanda)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from glosador_cli import __version__

DEFAULT_MCP_URL = "https://mcp.glosador.com.mx/mcp"
PROTOCOL_VERSION = "2025-06-18"
_REDACT_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")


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
    """Fallo de autenticacion o plan en Glosador (ExitCode 5)."""


class SourceUnverifiableError(Exception):
    """Fuente no verificable, error de red o documento no citable (ExitCode 6)."""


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

    if result.get("isError"):
        msg = str(payload.get("error") or payload.get("message") or "Error en tool MCP")
        raise SourceUnverifiableError(_redact(msg))
    return payload


class GlosadorMcpClient:
    """Cliente ligero MCP Streamable HTTP sobre httpx."""

    def __init__(
        self,
        api_key: str | None = None,
        endpoint: str | None = None,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        *,
        api_key_env: str = "GLOSADOR_API_KEY",
    ) -> None:
        key = (
            api_key
            if api_key is not None
            else (os.getenv(api_key_env, "").strip() or _read_dotenv_key(api_key_env))
        ).strip()
        if not key:
            raise AuthError(f"{api_key_env} no definida en el entorno.")
        self.api_key = key
        self.endpoint = (
            endpoint or os.getenv("GLOSADOR_MCP_URL") or DEFAULT_MCP_URL
        ).strip()
        self.session_id: str | None = None
        self._request_id = 0
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def __enter__(self) -> GlosadorMcpClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _post(self, body: dict[str, Any], *, notification: bool = False) -> dict[str, Any]:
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
        except httpx.HTTPError as exc:
            raise SourceUnverifiableError(_redact(f"Error de red MCP: {exc}")) from exc

        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid

        if resp.status_code in (401, 403):
            raise AuthError(_redact(f"Acceso denegado en Glosador (HTTP {resp.status_code})."))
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

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._request_id == 0:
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
    return out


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
        return {"ok": True, "total": d.get("total", len(items)), "items": items}

    texto = d.get("texto") or d.get("content") or d.get("extracto")
    if not texto and not d.get("public_id") and not d.get("id"):
        raise SourceUnverifiableError("Respuesta DOF sin resultados ni publicacion verificable.")
    out: dict[str, Any] = {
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
