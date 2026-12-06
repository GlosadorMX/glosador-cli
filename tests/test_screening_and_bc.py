"""Pruebas de corpus offline (cite), screening KYC exacto/fuzzy y grafo BC."""

from __future__ import annotations

import hashlib
import json
import socket
import sys
import time
from pathlib import Path

from typer.testing import CliRunner

from glosador_cli.app import app

ROOT = Path(__file__).resolve().parents[1]
CRM_PATH = ROOT / "examples" / "crm_clientes_dificiles.json"


def _block_network(monkeypatch) -> None:
    def _deny(*args, **kwargs):
        raise RuntimeError("Red bloqueada en pruebas locales")

    monkeypatch.setattr(socket, "socket", _deny)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)


def test_compliance_cite_offline_and_sha256(monkeypatch) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    res_list = runner.invoke(app, ["compliance", "cite", "--list"])
    assert res_list.exit_code == 0
    refs = json.loads(res_list.stdout)["refs"]
    assert "lfpiorpi:32" in refs
    assert "cff:49_Bis" in refs
    assert "dof:gYRqloDzM8TRLYf-GdQ" in refs

    started = time.perf_counter()
    res_32 = runner.invoke(app, ["compliance", "cite", "lfpiorpi:32"])
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert res_32.exit_code == 0
    assert elapsed_ms < 500
    payload = json.loads(res_32.stdout)
    assert payload["doc"] == "lfpiorpi"
    assert payload["sha256"] == hashlib.sha256(payload["txt"].encode("utf-8")).hexdigest()
    assert "ocho mil veinticinco" in payload["txt"]

    res_49 = runner.invoke(app, ["compliance", "cite", "cff:49_Bis"])
    assert res_49.exit_code == 0
    assert "49 bis" in json.loads(res_49.stdout)["art"].lower()

    assert "httpx" not in sys.modules


def test_check_screen_crm_batch_and_fuzzy(monkeypatch) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    res = runner.invoke(app, ["compliance", "check-screen", "--input", str(CRM_PATH)])
    assert res.exit_code == 2
    out = json.loads(res.stdout)
    assert out["total"] == 10
    assert out["hits_count"] >= 6
    assert out["hso"] is True

    by_id = {item["id"]: item for item in out["items"]}

    # CLI-04: SAT 69-B y 69-B Bis exacto por RFC del asociado
    assert "SAT_69B" in by_id["CLI-04"]["listas"]
    assert "SAT_69B_BIS" in by_id["CLI-04"]["listas"]
    assert by_id["CLI-04"]["sev"] == "BLOCK"

    # CLI-05: PDN S3S (ex-servidor publico)
    assert "PDN_S3S" in by_id["CLI-05"]["listas"]

    # CLI-06: OFAC fuzzy match ("Viktor K. Volkov-Sokolov" vs "Viktor Konstantinovich Volkov Sokolov") + GAFI/REFIPRE
    assert "OFAC_SLS" in by_id["CLI-06"]["listas"]
    assert "GAFI_REFIPRE" in by_id["CLI-06"]["listas"]

    # CLI-08: SAT 69 No Localizado
    assert "SAT_69_NO_LOCALIZADO" in by_id["CLI-08"]["listas"]

    # CLI-09: SAT 49 Bis + PDN S3P + Banco Mundial
    assert {"SAT_49_BIS", "PDN_S3P", "WORLD_BANK"}.issubset(set(by_id["CLI-09"]["listas"]))
    assert by_id["CLI-09"]["sev"] == "BLOCK"

    # CLI-10: Control negativo sin falsos positivos
    assert by_id["CLI-10"]["ok"] is True
    assert by_id["CLI-10"]["matches_count"] == 0

    assert "httpx" not in sys.modules


def test_check_bc_cli02_empate_25_and_forks(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    graph = {
        "fecha": "2026-12-05",
        "root_id": "FIDEI_404",
        "nodes": [
            {"id": "FIDEI_404", "nombre": "Fideicomiso Estrella Polar 404", "tipo": "fideicomiso", "jurisdiccion": "MX-QR"},
            {"id": "BVI_1", "nombre": "Aurelia Maritime Holdings Ltd.", "tipo": "persona_moral", "jurisdiccion": "VG", "rol": "fideicomisario"},
            {"id": "DE_1", "nombre": "Pegasus Coast Ventures LLC", "tipo": "persona_moral", "jurisdiccion": "US-DE"},
            {"id": "PF_1", "nombre": "Anastacia von Eschenbach-Mendoza", "tipo": "persona_fisica", "jurisdiccion": "MX", "grupo_familiar": "fam_eschenbach"},
            {"id": "PF_2", "nombre": "Leopoldo von Eschenbach-Mendoza", "tipo": "persona_fisica", "jurisdiccion": "AT", "grupo_familiar": "fam_eschenbach"},
            {"id": "PF_3", "nombre": "Archibaldo Mendoza-Keller", "tipo": "persona_fisica", "jurisdiccion": "MX", "grupo_familiar": "fam_eschenbach"},
            {"id": "PF_4", "nombre": "Ottilia Keller de Eschenbach", "tipo": "persona_fisica", "jurisdiccion": "AT", "grupo_familiar": "fam_eschenbach"},
        ],
        "edges": [
            {"parent_id": "BVI_1", "child_id": "FIDEI_404", "pct": 100},
            {"parent_id": "DE_1", "child_id": "BVI_1", "pct": 100},
            {"parent_id": "PF_1", "child_id": "DE_1", "pct": 25},
            {"parent_id": "PF_2", "child_id": "DE_1", "pct": 25},
            {"parent_id": "PF_3", "child_id": "DE_1", "pct": 25},
            {"parent_id": "PF_4", "child_id": "DE_1", "pct": 25},
        ],
    }
    graph_file = tmp_path / "bc_cli02.json"
    graph_file.write_text(json.dumps(graph), encoding="utf-8")

    runner = CliRunner()
    cons = runner.invoke(
        app, ["compliance", "check-bc", "--input", str(graph_file), "--stance", "conservadora"]
    )
    assert cons.exit_code == 2
    d_cons = json.loads(cons.stdout)
    assert d_cons["hso"] is True
    assert d_cons["forks"][0]["id"] == "C-01"
    assert len(d_cons["calc"]["bc_cff"]) == 4
    assert len(d_cons["calc"]["bc_pld"]) == 4

    lit = runner.invoke(
        app, ["compliance", "check-bc", "--input", str(graph_file), "--stance", "literal"]
    )
    assert lit.exit_code == 2
    d_lit = json.loads(lit.stdout)
    assert d_lit["forks"][0]["postura_activa"] == "literal"
    assert len(d_lit["calc"]["bc_cff"]) == 4
    assert len(d_lit["calc"]["bc_pld"]) == 0
