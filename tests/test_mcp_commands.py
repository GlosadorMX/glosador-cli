"""Pruebas de comandos MCP generalistas, reintentos, errores 5/6 y poda."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from glosador_cli.mcp_client import (
    AuthError,
    GlosadorMcpClient,
    SourceUnverifiableError,
    normalize_biblioteca_consultar,
    normalize_cuenta_planes,
    normalize_dof_consultar_batch,
    normalize_jurisprudencia_consultar,
    normalize_ley_estructura,
    normalize_ley_leer_batch,
    normalize_radar_consultar,
)


def test_normalizers_prune_bloat_and_handle_partials() -> None:
    est = normalize_ley_estructura(
        {
            "data": {
                "documento": "LFPIORPI",
                "documento_id": "lfpiorpi",
                "tipo": "ley",
                "ultima_reforma": "16-07-2025",
                "total_articulos": 73,
                "total_transitorios": 20,
                "citable": True,
                "authority_url": "https://glosador.com.mx/lfpiorpi",
                "texto": "X" * 50000,
                "sections": [{"id": "s1", "titulo": "Capitulo I", "rango": "1-10"}],
            }
        }
    )
    assert est["doc"] == "lfpiorpi"
    assert "texto" not in est
    assert est["items"][0]["titulo"] == "Capitulo I"

    batch = normalize_ley_leer_batch(
        {
            "total": 2,
            "exitosas": 1,
            "fallidas": 1,
            "results": [
                {
                    "index": 0,
                    "ok": True,
                    "consulta": {"documento": "lfpiorpi", "articulo": "32"},
                    "resultado": {"data": {"documento_id": "lfpiorpi", "articulo": "32", "citable": True, "texto": "Art. 32..."}},
                },
                {
                    "index": 1,
                    "ok": False,
                    "consulta": {"documento": "falso", "articulo": "1"},
                    "error": "Documento no encontrado",
                },
            ],
        }
    )
    assert batch["exitosas"] == 1
    assert batch["fallidas"] == 1
    assert batch["items"][0]["ok"] is True
    assert batch["items"][1]["ok"] is False

    dof_batch = normalize_dof_consultar_batch(
        {
            "total": 1,
            "results": [
                {
                    "index": 0,
                    "ok": True,
                    "consulta": {"query": "UMA"},
                    "resultado": {"data": {"total": 1, "results": [{"public_id": "abc", "fecha": "2026-01-09", "title": "UMA"}]}},
                }
            ],
        }
    )
    assert dof_batch["exitosas"] == 1
    assert dof_batch["items"][0]["items"][0]["id"] == "abc"

    juris_one = normalize_jurisprudencia_consultar(
        {
            "data": {
                "registro_digital": "2032415",
                "clave": "VI.3o.A.54 A (12a.)",
                "rubro": "INTERES JURIDICO",
                "texto": "Texto integro de la tesis.",
                "citable": True,
                "embedding_v1": [0.1] * 256,
                "search_vector": "'interes':1",
                "rubro_vector": "'interes':1",
                "raw_json": {"huge": "blob" * 500},
            }
        }
    )
    for bloated in ("embedding_v1", "search_vector", "rubro_vector", "raw_json"):
        assert bloated not in juris_one
    assert juris_one["registro"] == "2032415"

    with pytest.raises(SourceUnverifiableError):
        normalize_jurisprudencia_consultar({"data": {"citable": False, "texto": "no citable"}})

    bib = normalize_biblioteca_consultar(
        {"data": {"recurso": "carpetas", "carpetas": [{"id": 1, "nombre": "Fiscal", "tipo": "ley"}]}}
    )
    assert bib["items"][0]["nombre"] == "Fiscal"

    rad = normalize_radar_consultar(
        {"data": {"unread_count": 2, "rules": [{"id": 4, "name": "UMA", "keyword_filter": "UMA"}], "matches": [{"id": 9}]}}
    )
    assert rad["unread_count"] == 2
    assert rad["rules_count"] == 1
    assert rad["items"] == [{"id": 9}]

    planes = normalize_cuenta_planes(
        {"currency": "MXN", "tax_included": True, "plans": [{"id": "enterprise", "name": "Enterprise", "price_mxn": 9999}]}
    )
    assert planes["items"][0]["id"] == "enterprise"


def test_retry_read_only_vs_zero_retry_write_and_error_classification() -> None:
    calls: list[str] = []
    attempts = 0

    def handler_read_retry(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body["method"])
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="Service temporarily unavailable")
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"plans": []}}},
        )

    with GlosadorMcpClient(api_key="k", transport=httpx.MockTransport(handler_read_retry)) as c:
        out = c.call_tool("cuenta_ver_planes", {}, read_only=True, retries=1, retry_delay=0.0)
    assert out == {"plans": []}
    assert attempts == 2

    write_attempts = 0

    def handler_write_no_retry(request: httpx.Request) -> httpx.Response:
        nonlocal write_attempts
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        write_attempts += 1
        return httpx.Response(503, text="Service unavailable")

    with pytest.raises(SourceUnverifiableError):
        with GlosadorMcpClient(api_key="k", transport=httpx.MockTransport(handler_write_no_retry)) as c:
            c.call_tool("biblioteca_gestionar", {"accion": "crear_carpeta"}, read_only=False, retries=1, retry_delay=0.0)
    assert write_attempts == 1

    # 429 y daily_quota_exceeded / falta mcp.write -> AuthError (exit 5)
    def handler_quota(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "isError": True,
                    "structuredContent": {"status": "daily_quota_exceeded", "error": "Cuota diaria agotada"},
                },
            },
        )

    with pytest.raises(AuthError):
        with GlosadorMcpClient(api_key="k", transport=httpx.MockTransport(handler_quota)) as c:
            c.call_tool("ley_buscar", {"query": "LFPIORPI"})


def test_mcp_cli_commands_validation_raw_and_dispatch(tmp_path: Path, monkeypatch) -> None:
    recorded: list[tuple[str, dict[str, Any], bool]] = []

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def call_tool(self, name: str, args: dict[str, Any], *, read_only: bool = True, **_: Any) -> dict[str, Any]:
            recorded.append((name, args, read_only))
            if name == "jurisprudencia_consultar":
                return {
                    "data": {
                        "total": 1,
                        "match_total": 1,
                        "truncated": False,
                        "results": [{"registro_digital": "2032415", "rubro": "TESIS"}],
                    }
                }
            if name == "ley_leer":
                return {
                    "data": {
                        "documento": "LFPIORPI",
                        "documento_id": "lfpiorpi",
                        "sections": [{"id": "s1", "titulo": "Cap I"}],
                        "extra_raw_field": "PRESENTE",
                    }
                }
            if name == "ley_leer_batch":
                return {
                    "total": len(args["consultas"]),
                    "results": [
                        {
                            "index": 0,
                            "ok": True,
                            "consulta": args["consultas"][0],
                            "resultado": {"data": {"documento_id": "lfpiorpi", "articulo": "32", "citable": True, "texto": "Art 32"}},
                        }
                    ],
                }
            if name == "dof_consultar" and "consultas" in args:
                return {"data": {"total": 1, "results": [{"index": 0, "ok": True, "consulta": args["consultas"][0], "resultado": {"data": {"total": 0, "results": []}}}]}}
            if name == "revision_kyc":
                return {"data": {"ok": True, "modo": "lote" if "objetivos" in args else "individual", "severidad": "INFO", "codigo": "ALLOWED", "coincidencias": []}}
            if name in ("biblioteca_gestionar", "radar_gestionar", "feedback"):
                return {"data": {"ok": True, "accion": args.get("accion") or args.get("feedback_type")}}
            if name == "cuenta_ver_planes":
                return {"currency": "MXN", "plans": [{"id": "enterprise", "name": "Enterprise", "price_mxn": 9999}]}
            return {"data": {"recurso": "carpetas", "carpetas": []}}

    import glosador_cli.mcp_client as mc

    monkeypatch.setattr(mc, "GlosadorMcpClient", _FakeClient)
    runner = CliRunner()

    # --raw preserva extra_raw_field
    r_raw = runner.invoke(app, ["--raw", "ley", "estructura", "lfpiorpi"])
    assert r_raw.exit_code == 0
    assert json.loads(r_raw.stdout)["data"]["extra_raw_field"] == "PRESENTE"

    assert runner.invoke(app, ["ley", "leer-batch", "lfpiorpi:32:I"]).exit_code == 0
    dof_batch_file = tmp_path / "dof_batch.json"
    dof_batch_file.write_text(json.dumps([{"query": "UMA"}]), encoding="utf-8")
    assert runner.invoke(app, ["dof", "consultar-batch", "--input", str(dof_batch_file)]).exit_code == 0
    assert runner.invoke(app, ["juris", "consultar", "interes", "--doc", "cff", "--art", "69-B"]).exit_code == 0
    assert runner.invoke(app, ["biblioteca", "consultar", "--recurso", "carpetas"]).exit_code == 0
    assert runner.invoke(app, ["biblioteca", "gestionar", "crear_carpeta", "--carpeta", "Fiscal", "--dry-run"]).exit_code == 0
    assert runner.invoke(app, ["radar", "gestionar", "pausar", "--regla-id", "4"]).exit_code == 0
    assert runner.invoke(app, ["cuenta", "planes"]).exit_code == 0
    assert runner.invoke(app, ["feedback", "enviar", "missing_result", "--tool", "ley_buscar"]).exit_code == 0
    assert runner.invoke(app, ["kyc", "revisar", "Constructora Demo", "--rfc", "CDE190101AA1"]).exit_code == 0

    writes = [(name, ro) for name, _, ro in recorded if not ro]
    assert writes == [
        ("biblioteca_gestionar", False),
        ("radar_gestionar", False),
        ("feedback", False),
    ]

    # Errores de entrada -> exit 3
    for bad in (
        ["ley", "leer-batch"],
        ["ley", "leer-batch", "sin_dos_puntos"],
        ["juris", "consultar", "--art", "32"],
        ["biblioteca", "gestionar", "accion_inexistente"],
        ["radar", "gestionar", "pausar"],
        ["feedback", "enviar", "tipo_inexistente"],
        ["kyc", "revisar"],
    ):
        res = runner.invoke(app, bad)
        assert res.exit_code == 3, f"{bad}: {res.stdout}"
        assert json.loads(res.stdout)["code"] == "INVALID_INPUT"


def test_schema_lists_all_12_mcp_tools(monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    runner = CliRunner()
    res = runner.invoke(app, ["schema"])
    assert res.exit_code == 0
    cmds = json.loads(res.stdout)["commands"]
    for expected in (
        "ley buscar",
        "ley estructura",
        "ley leer",
        "ley leer-batch",
        "dof consultar",
        "dof consultar-batch",
        "juris consultar",
        "biblioteca consultar",
        "biblioteca gestionar",
        "radar consultar",
        "radar gestionar",
        "cuenta planes",
        "feedback enviar",
        "kyc revisar",
    ):
        assert expected in cmds
    # Solo consultar `schema` no carga httpx
    assert "httpx" not in sys.modules


def test_feedback_enviar_supports_stale_law_and_suggestion_aliases(monkeypatch) -> None:
    seen: list[dict[str, object]] = []

    class _FakeClient:
        def __init__(self, **_kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def call_tool(self, name: str, args: dict[str, object], *, read_only: bool = True):
            seen.append({"name": name, "args": args, "read_only": read_only})
            return {"data": {"ok": True, "feedback_type": args.get("feedback_type")}}

    import glosador_cli.mcp_client as mc

    monkeypatch.setattr(mc, "GlosadorMcpClient", _FakeClient)
    runner = CliRunner()

    r1 = runner.invoke(app, ["feedback", "enviar", "stale_law", "--comment", "Falta reforma"])
    r2 = runner.invoke(app, ["feedback", "enviar", "stale_content", "--comment", "compat"])
    r3 = runner.invoke(app, ["feedback", "enviar", "sugerencia", "--comment", "Mejora UX"])
    r4 = runner.invoke(app, ["feedback", "enviar", "suggestion", "--comment", "Add filter"])

    assert all(r.exit_code == 0 for r in (r1, r2, r3, r4))
    assert [row["args"]["feedback_type"] for row in seen] == ["stale_law", "stale_law", "other", "other"]
    assert seen[2]["args"]["comment"] == "Mejora UX"
    assert all(row["read_only"] is False for row in seen)
