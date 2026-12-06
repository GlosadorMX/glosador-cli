"""Pruebas de usabilidad: ley estructura(value), juris limpio, --format text y install-skill."""

from __future__ import annotations

import json
import re
import socket
import sys
from pathlib import Path

from typer.testing import CliRunner

from glosador_cli.app import app
from glosador_cli.mcp_client import normalize_jurisprudencia_consultar, normalize_ley_estructura

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
ROOT = Path(__file__).resolve().parents[1]


def test_normalize_ley_estructura_value_and_juris_cleanup() -> None:
    est = normalize_ley_estructura(
        {
            "data": {
                "documento": "LFPIORPI",
                "documento_id": "lfpiorpi",
                "sections": [{"kind": "capitulo", "value": "Capitulo I — Disposiciones Preliminares"}],
            }
        }
    )
    assert est["items"] == [
        {"tipo": "capitulo", "titulo": "Capitulo I — Disposiciones Preliminares"}
    ]

    juris_list = normalize_jurisprudencia_consultar(
        {
            "data": {
                "total": 1,
                "match_total": 40,
                "truncated": True,
                "nota_truncado": "Mostrando 1; sube max_resultados (max 200) para ver mas.",
                "results": [
                    {
                        "registro_digital": "2028356",
                        "clave": "2a./J. 18/2024 (11a.)",
                        "rubro": "BENEFICIARIOS CONTROLADORES.",
                        "materia": '["Constitucional", "Administrativa"]',
                        "epoca": "11a.",
                        "instancia": "SCJN",
                        "fecha_publicacion": "2024-03-08",
                        "snippet": "obligacion de <b>beneficiario</b> <b>controlador</b>",
                        "citable": True,
                        "glosador_url": "https://glosador.com.mx/dashboard#sjf/2028356",
                    }
                ],
            }
        }
    )
    j0 = juris_list["items"][0]
    assert j0["materia"] == ["Constitucional", "Administrativa"]
    assert j0["snippet"] == "obligacion de beneficiario controlador"
    assert "--limit" in juris_list["nota_truncado"]
    assert "max_resultados" not in juris_list["nota_truncado"]

    juris_one = normalize_jurisprudencia_consultar(
        {
            "data": {
                "registro_digital": "2028356",
                "rubro": "RUBRO",
                "materia": '["Fiscal"]',
                "texto": "Texto de tesis.",
                "citable": True,
            }
        }
    )
    assert juris_one["materia"] == ["Fiscal"]


def test_format_text_outputs_and_profile_default_text(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "glosador_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_PROFILE", raising=False)
    runner = CliRunner()

    # Articulo offline via cite --format text
    cite_res = runner.invoke(app, ["compliance", "cite", "lfpiorpi:32", "--format", "text"])
    assert cite_res.exit_code == 0
    assert not ANSI_RE.search(cite_res.stdout)
    assert "lfpiorpi Art." in cite_res.stdout
    assert "URL:" in cite_res.stdout

    # Dictamen compliance --format text (exit 2)
    tx_res = runner.invoke(
        app,
        ["compliance", "check-tx", "--input", str(ROOT / "examples" / "tx_apartado.json"), "--format", "text"],
    )
    assert tx_res.exit_code == 2
    assert "[WARN] PLD_ACUMULACION_6M" in tx_res.stdout
    assert "Fundamento:" in tx_res.stdout

    # Error estructurado con --format text -> exit 3 legible
    err_res = runner.invoke(app, ["schema", "no_existe", "--format", "text"])
    assert err_res.exit_code == 3
    assert "[ERROR UNKNOWN_COMMAND]" in err_res.stdout

    # Perfil con --default-format text heredado por doctor
    init_res = runner.invoke(app, ["profile", "init", "lectura_txt", "--default-format", "text"])
    assert init_res.exit_code == 0
    assert "Guardado" not in init_res.stdout  # sin --default-format en init mismo salvo que se pida
    doc_res = runner.invoke(app, ["doctor", "--fecha", "2026-12-05"])
    assert doc_res.exit_code == 0
    assert "active_profile: lectura_txt" in doc_res.stdout


def test_install_skill_offline_overwrite_print_and_schema(tmp_path: Path, monkeypatch) -> None:
    def _deny_socket(*args, **kwargs):
        raise RuntimeError("install-skill no debe abrir sockets")

    monkeypatch.setattr(socket, "socket", _deny_socket)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "glosador_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_PROFILE", raising=False)
    runner = CliRunner()

    # --print imprime SKILL.md sin escribir disco
    pr = runner.invoke(app, ["install-skill", "--print"])
    assert pr.exit_code == 0
    assert "name: glosador-cli" in pr.stdout

    # Escribe en --dest personalizado
    dest_dir = tmp_path / "agent_skills"
    ins = runner.invoke(app, ["install-skill", "--dest", str(dest_dir)])
    assert ins.exit_code == 0
    payload = json.loads(ins.stdout)
    written = Path(payload["path"])
    assert written == dest_dir / "SKILL.md"
    assert written.is_file()
    assert payload["target"] == "custom"

    # Sin --overwrite rechaza sobrescritura con exit 3
    dup = runner.invoke(app, ["install-skill", "--dest", str(dest_dir)])
    assert dup.exit_code == 3
    assert json.loads(dup.stdout)["code"] == "SKILL_EXISTS"

    # Con --overwrite reemplaza con exit 0
    ov = runner.invoke(app, ["install-skill", "--dest", str(dest_dir), "--overwrite"])
    assert ov.exit_code == 0

    # Registrado en schema y sin cargar httpx
    sch = runner.invoke(app, ["schema", "install-skill"])
    assert sch.exit_code == 0
    assert json.loads(sch.stdout)["local_only"] is True
    assert "httpx" not in sys.modules
