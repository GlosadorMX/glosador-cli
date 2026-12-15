"""Pruebas de NOM-247, Privacidad LFPDPPP, rulepack-verify, --version y bc_graph en CRM."""

from __future__ import annotations

import json
import shutil
import socket
import sys
from pathlib import Path

from typer.testing import CliRunner

from glosador_cli.app import app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def _block_network(monkeypatch) -> None:
    def _deny(*args, **kwargs):
        raise RuntimeError("Red bloqueada en pruebas locales")

    monkeypatch.setattr(socket, "socket", _deny)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)


def test_check_nom247_missing_and_clean(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    res_bad = runner.invoke(
        app, ["compliance", "check-nom247", "--input", str(EXAMPLES / "nom247_apartado.json")]
    )
    assert res_bad.exit_code == 2
    out_bad = json.loads(res_bad.stdout)
    assert out_bad["code"] == "NOM247_BLOQUEO_PUBLICACION"
    assert out_bad["sev"] == "BLOCK"
    assert out_bad["hso"] is True
    assert "folio_rpca" in out_bad["calc"]["missing"]
    assert len(out_bad["calc"]["evidence_sha256"]) == 64

    clean_file = tmp_path / "nom247_ok.json"
    clean_file.write_text(
        json.dumps({
            "fecha": "2026-12-05",
            "inmueble_ref": "Casa-10",
            "precio_total_mxn": 3200000,
            "m2_construccion": 140,
            "es_preventa": True,
            "folio_rpca": "RPCA-2026-9991",
            "incluye_desglose_costos": True,
            "licencia_construccion_vigente": True,
            "carta_derechos_entregada": True,
            "aviso_privacidad_entregado": True,
            "clausula_retracto_5d": True,
        }),
        encoding="utf-8",
    )
    res_ok = runner.invoke(app, ["compliance", "check-nom247", "--input", str(clean_file)])
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.stdout)["code"] == "ALLOWED"
    assert "httpx" not in sys.modules


def test_check_privacidad_consent_and_clean(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    res_bad = runner.invoke(
        app, ["compliance", "check-privacidad", "--input", str(EXAMPLES / "privacidad_kyc.json")]
    )
    assert res_bad.exit_code == 2
    out_bad = json.loads(res_bad.stdout)
    assert out_bad["code"] == "PRIVACIDAD_BLOQUEO_CONSENTIMIENTO"
    assert out_bad["sev"] == "BLOCK"
    assert any(f["doc"] == "lfpdppp" and f["art"] == "7" for f in out_bad["fund"])

    clean_file = tmp_path / "priv_ok.json"
    clean_file.write_text(
        json.dumps({
            "fecha": "2026-12-05",
            "aviso_privacidad_previo": True,
            "recaba_datos_patrimoniales_kyc": True,
            "consentimiento_expreso_patrimonial": True,
            "clausula_transferencias_autoridad_notario": True,
            "mecanismo_arco_activo": True,
            "revision_humana_decision_automatizada": True,
            "retencion_pii_en_nube_terceros": False,
        }),
        encoding="utf-8",
    )
    res_ok = runner.invoke(app, ["compliance", "check-privacidad", "--input", str(clean_file)])
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.stdout)["code"] == "ALLOWED"


def test_rulepack_verify_ok_stale_and_tamper(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    res_ok = runner.invoke(
        app, ["compliance", "rulepack-verify", "--fecha", "2026-12-05"]
    )
    assert res_ok.exit_code == 0
    out_ok = json.loads(res_ok.stdout)
    assert out_ok["ok"] is True
    assert out_ok["corpus_verified"] >= 21

    res_stale = runner.invoke(
        app, ["compliance", "rulepack-verify", "--fecha", "2027-02-01"]
    )
    assert res_stale.exit_code == 4
    assert json.loads(res_stale.stdout)["code"] == "RULEPACK_STALE"

    # Manipular un archivo de corpus en copia temporal -> exit 6 (CORPUS_CORRUPT)
    src_bundle = ROOT / "src" / "lex_core" / "rulepacks" / "inmobiliario-mx" / "2026.12.01"
    tampered = tmp_path / "bundle_tampered"
    shutil.copytree(src_bundle, tampered)
    (tampered / "corpus" / "lfpiorpi" / "32.json").write_text(
        json.dumps({
            "ref": "lfpiorpi:32",
            "doc": "lfpiorpi",
            "art": "32",
            "dof": "16-07-2025",
            "url": "https://glosador.com.mx/lfpiorpi/32",
            "sha256": "0" * 64,
            "txt": "texto alterado",
        }),
        encoding="utf-8",
    )
    res_tamper = runner.invoke(
        app,
        ["compliance", "rulepack-verify", "--fecha", "2026-12-05", "--rulepack", str(tampered)],
    )
    assert res_tamper.exit_code == 6
    assert json.loads(res_tamper.stdout)["code"] == "CORPUS_CORRUPT"


def test_cli_version_and_bc_in_crm(monkeypatch) -> None:
    _block_network(monkeypatch)
    runner = CliRunner()

    from glosador_cli import __version__

    res_ver = runner.invoke(app, ["--version"])
    assert res_ver.exit_code == 0
    ver = json.loads(res_ver.stdout)
    assert ver["version"] == __version__
    assert ver["rulepack"] == "2026.12.01"

    res_bc = runner.invoke(
        app, ["compliance", "check-bc", "--input", str(EXAMPLES / "bc_cli02.json")]
    )
    assert res_bc.exit_code == 2
    assert json.loads(res_bc.stdout)["forks"][0]["id"] == "C-01"

    res_crm = runner.invoke(
        app, ["compliance", "check-crm", "--input", str(EXAMPLES / "crm_clientes_dificiles.json")]
    )
    assert res_crm.exit_code == 2
    by_id = {it["id"]: it for it in json.loads(res_crm.stdout)["items"]}
    assert any(f["id"] == "C-01" for f in by_id["CLI-02"]["compliance_channel"]["forks"])
    assert any(f["id"] == "C-07" for f in by_id["CLI-07"]["compliance_channel"]["forks"])
    assert "httpx" not in sys.modules
