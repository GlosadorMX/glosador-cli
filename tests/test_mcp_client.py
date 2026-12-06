"""Pruebas de transporte MCP Streamable HTTP (mock) y ahorro de tokens."""

from __future__ import annotations

import json

import httpx
import pytest

from glosador_cli.mcp_client import (
    AuthError,
    GlosadorMcpClient,
    SourceUnverifiableError,
    normalize_dof_consultar,
    normalize_ley_buscar,
    normalize_ley_leer,
)

# Envelopes representativos del tamano real de Glosador MCP (observados en sesion)
RAW_LEY_BUSCAR = {
    "metadata": {
        "resolution_basis": "registered_instrument_alias",
        "matched_alias": "LFPIORPI",
        "resolved_document": "lfpiorpi",
        "fetch_ids": ["lfpiorpi"],
    },
    "data": {
        "total": 1,
        "totales_por_tier": {"corpus": 1, "secundario": 0, "dof": 0},
        "documents": [
            {
                "id": "lfpiorpi",
                "nombre": "Ley Federal para la Prevención e Identificación de Operaciones con Recursos de Procedencia Ilícita",
                "tipo": "ley",
                "materia": "Prevención de Lavado y Cumplimiento",
                "tier": "corpus",
                "total_articulos": 73,
                "total_transitorios": 20,
                "ultima_reforma": "16-07-2025",
                "reformas": [
                    {"dof_id": 2914, "fecha": "2025-07-16", "titulo": "Decreto por el que se reforman y adicionan diversas disposiciones..."}
                    for _ in range(4)
                ],
                "vigencia_status": "vigente",
                "glosador_url": "https://glosador.com.mx/dashboard#biblioteca/lfpiorpi",
                "naturaleza": "compilacion",
                "read": {"tool": "ley_buscar", "arguments": {"query": "lfpiorpi"}},
            }
        ],
        "subconjuntos": {"vigente": [{"id": "lfpiorpi", "padding": "x" * 1200}], "abrogado": []},
        "criterio_subconjuntos": "Los subconjuntos son una agrupación interna...",
    },
}

RAW_LEY_LEER = {
    "enlaces_para_citar": ["[Art. 32, LFPIORPI](https://glosador.com.mx/lfpiorpi/32)"],
    "data": {
        "citable": True,
        "documento_id": "lfpiorpi",
        "articulo": "32",
        "dof_ultima_reforma": "16-07-2025",
        "glosador_url": "https://glosador.com.mx/lfpiorpi/32",
        "texto": "Queda prohibido dar cumplimiento a obligaciones... VIII. Consignación de pago.",
        "content_integrity": {"text": {"status": "delivered"}, "padding": "y" * 800},
        "content_notice": "El alcance del texto entregado se indica en text_scope..." * 4,
        "reformas": [{"accion": "reformado", "fechas_dof": ["16-07-2025"]}],
        "cross_refs": [{"target_doc_id": "cpeum", "anchor_text": "Constitución"}],
    },
}


def test_mcp_streamable_json_and_sse() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body["method"])
        if body["method"] == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "sess-123"},
                json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-06-18"}},
            )
        if body["method"] == "notifications/initialized":
            assert request.headers.get("Mcp-Session-Id") == "sess-123"
            return httpx.Response(202)
        if body["method"] == "tools/call":
            sse = (
                "event: message\n"
                f"data: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'structuredContent': RAW_LEY_BUSCAR}})}\n\n"
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse)
        raise AssertionError(body["method"])

    with GlosadorMcpClient(
        api_key="test-secret-key", transport=httpx.MockTransport(handler)
    ) as client:
        raw = client.call_tool("ley_buscar", {"query": "LFPIORPI", "documento": ""})

    assert calls == ["initialize", "notifications/initialized", "tools/call"]
    compact = normalize_ley_buscar(raw)
    assert compact["items"][0]["doc"] == "lfpiorpi"
    assert compact["items"][0]["vig"] == "vigente"


def test_mcp_auth_error_redacts_secret_and_unverifiable() -> None:
    def auth_fail(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized Bearer super-secret-token")

    with pytest.raises(AuthError) as exc_info:
        with GlosadorMcpClient(
            api_key="super-secret-token", transport=httpx.MockTransport(auth_fail)
        ) as client:
            client.call_tool("ley_buscar", {"query": "LFPIORPI"})
    assert "super-secret-token" not in str(exc_info.value)

    with pytest.raises(SourceUnverifiableError):
        normalize_ley_leer({"data": {"citable": False, "texto": "algo"}})


def test_token_savings_vs_raw_mcp() -> None:
    raw_buscar_str = json.dumps(RAW_LEY_BUSCAR, ensure_ascii=False, separators=(",", ":"))
    cli_buscar_str = json.dumps(
        normalize_ley_buscar(RAW_LEY_BUSCAR), ensure_ascii=False, separators=(",", ":")
    )
    assert len(cli_buscar_str) < len(raw_buscar_str) * 0.30

    raw_leer_str = json.dumps(RAW_LEY_LEER, ensure_ascii=False, separators=(",", ":"))
    cli_leer_str = json.dumps(
        normalize_ley_leer(RAW_LEY_LEER), ensure_ascii=False, separators=(",", ":")
    )
    assert len(cli_leer_str) < len(raw_leer_str) * 0.35

    dof_norm = normalize_dof_consultar(
        {"data": {"total": 1, "results": [{"public_id": "gJ2kbEkqt5vBvmBiebg", "fecha": "2026-01-09", "title": "UMA"}]}}
    )
    assert dof_norm["items"][0]["id"] == "gJ2kbEkqt5vBvmBiebg"
