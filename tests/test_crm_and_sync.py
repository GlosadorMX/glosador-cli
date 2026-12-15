"""Pruebas de canario C-07 (condo-hotel), check-crm unificado y sync lists."""

from __future__ import annotations

import hashlib
import json
import socket
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from typer.testing import CliRunner

from glosador_cli.app import app
from lex_core import FiscalInput, check_fiscal, load_rulepack

ROOT = Path(__file__).resolve().parents[1]
CRM_PATH = ROOT / "examples" / "crm_clientes_dificiles.json"


def _block_network(monkeypatch) -> None:
    def _deny(*args, **kwargs):
        raise RuntimeError("Red bloqueada en pruebas locales")

    monkeypatch.setattr(socket, "socket", _deny)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)


def test_fiscal_condo_hotel_canario_c07() -> None:
    rp = load_rulepack()
    cons = check_fiscal(
        FiscalInput(
            fecha=date(2026, 12, 5),
            valor_terreno_mxn=Decimal("1000000"),
            valor_construccion_habitacional_mxn=Decimal("4500000"),
            valor_construccion_comercial_mxn=Decimal("1500000"),
            monto_efectivo_mxn=Decimal("0"),
            es_condo_hotel=True,
            stance="conservadora",
        ),
        rp,
    )
    assert cons.ok is False
    assert cons.code == "FISCAL_CANARIO_CONDO_HOTEL"
    assert cons.calc["iva_mxn"] == 960000.0
    assert cons.forks[0].id == "C-07"

    lit = check_fiscal(
        FiscalInput(
            fecha=date(2026, 12, 5),
            valor_terreno_mxn=Decimal("1000000"),
            valor_construccion_habitacional_mxn=Decimal("4500000"),
            valor_construccion_comercial_mxn=Decimal("1500000"),
            monto_efectivo_mxn=Decimal("0"),
            es_condo_hotel=True,
            stance="literal",
        ),
        rp,
    )
    assert lit.code == "FISCAL_CANARIO_CONDO_HOTEL"
    assert lit.calc["iva_mxn"] == 240000.0
    assert lit.forks[0].id == "C-07"
    assert "delta_iva_mxn=720000.00" in lit.forks[0].impacto


def test_check_crm_unified_offline(monkeypatch) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()
    res = runner.invoke(
        app,
        ["compliance", "check-crm", "--input", str(CRM_PATH), "--stance", "conservadora"],
    )
    assert res.exit_code == 2
    out = json.loads(res.stdout)
    assert out["total"] == 10
    assert out["clean"] == 1
    assert out["hso"] is True

    by_id = {it["id"]: it for it in out["items"]}
    assert by_id["CLI-10"]["public_gate"]["status"] == "ALLOWED"
    assert by_id["CLI-03"]["public_gate"]["status"] == "BLOCKED"
    assert by_id["CLI-04"]["public_gate"]["status"] == "BLOCKED"
    assert by_id["CLI-09"]["public_gate"]["status"] == "BLOCKED"
    # Cero tipping-off en public_gate
    for it in out["items"]:
        msg = it["public_gate"]["msg"].upper()
        assert "OFAC" not in msg and "69-B" not in msg and "PDN" not in msg
    assert any(f["id"] == "C-07" for f in by_id["CLI-07"]["compliance_channel"]["forks"])
    assert "httpx" not in sys.modules


def test_sync_lists_local_and_sha256(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    entries = [
        {
            "lista": "SAT_69B",
            "estatus": "definitivo",
            "rfc": "TEST99010169B",
            "nombre": "Empresa Fantasma Snapshot SA de CV",
            "aliases": [],
            "oficio_dof": "500-05-TEST",
            "fund_ref": "cff:69-B",
        }
    ]
    entries_sha = hashlib.sha256(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    snap = {
        "schema_version": "glosador.watchlist_snapshot.v1",
        "version": "2026.12.05",
        "generated_at_cdmx": "2026-12-05T19:00:00-06:00",
        "sha256": entries_sha,
        "jurisdicciones_riesgo": {},
        "entries": entries,
    }
    raw_bytes = json.dumps(snap).encode("utf-8")
    good_sha = hashlib.sha256(raw_bytes).hexdigest()
    src = tmp_path / "snap.json"
    dest = tmp_path / "local" / "latest.json"
    src.write_bytes(raw_bytes)

    runner = CliRunner()
    res_bad = runner.invoke(
        app, ["sync", "lists", "--source", str(src), "--dest", str(dest), "--sha256", "0" * 64]
    )
    assert res_bad.exit_code == 6

    res_ok = runner.invoke(
        app, ["sync", "lists", "--source", str(src), "--dest", str(dest), "--sha256", good_sha]
    )
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.stdout)["entries_count"] == 1

    target_file = tmp_path / "target.json"
    target_file.write_text(
        json.dumps({"id": "T-1", "nombre": "Empresa Fantasma Snapshot", "rfc": "TEST99010169B"}),
        encoding="utf-8",
    )
    res_screen = runner.invoke(
        app,
        ["compliance", "check-screen", "--input", str(target_file), "--watchlists", str(dest)],
    )
    assert res_screen.exit_code == 2
    assert json.loads(res_screen.stdout)["code"] == "SCREEN_BLOCK_HIT"
    assert "httpx" not in sys.modules
