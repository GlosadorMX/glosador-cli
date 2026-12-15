"""Pruebas exhaustivas de ayuda (-h/--help), errores de uso (exit 3) y --stance."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from glosador_cli.app import app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

GROUP_PATHS: list[list[str]] = [
    [],
    ["profile"],
    ["auth"],
    ["compliance"],
    ["sync"],
    ["ley"],
    ["dof"],
    ["juris"],
    ["biblioteca"],
    ["radar"],
    ["cuenta"],
    ["feedback"],
    ["kyc"],
    ["listas"],
]

LEAF_PATHS: list[list[str]] = [
    ["doctor"],
    ["install-skill"],
    ["verify-cert"],
    ["schema"],
    ["profile", "init"],
    ["profile", "list"],
    ["profile", "show"],
    ["profile", "use"],
    ["auth", "login"],
    ["auth", "status"],
    ["auth", "logout"],
    ["compliance", "check-tx"],
    ["compliance", "check-fiscal"],
    ["compliance", "cite"],
    ["compliance", "check-screen"],
    ["compliance", "check-bc"],
    ["compliance", "check-crm"],
    ["compliance", "check-nom247"],
    ["compliance", "check-privacidad"],
    ["compliance", "rulepack-verify"],
    ["sync", "lists"],
    ["sync", "params"],
    ["sync", "rulepack"],
    ["ley", "buscar"],
    ["ley", "estructura"],
    ["ley", "leer"],
    ["ley", "leer-batch"],
    ["dof", "consultar"],
    ["dof", "consultar-batch"],
    ["juris", "consultar"],
    ["biblioteca", "consultar"],
    ["biblioteca", "gestionar"],
    ["radar", "consultar"],
    ["radar", "gestionar"],
    ["cuenta", "planes"],
    ["feedback", "enviar"],
    ["kyc", "revisar"],
    ["listas", "verificar"],
]

ALL_HELP_PATHS: list[list[str]] = GROUP_PATHS + LEAF_PATHS


@pytest.mark.parametrize("cmd_path", ALL_HELP_PATHS)
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_and_short_h_coherent(cmd_path: list[str], flag: str) -> None:
    runner = CliRunner()
    res = runner.invoke(app, [*cmd_path, flag])
    assert res.exit_code == 0, f"{cmd_path} {flag}: {res.stdout}"
    assert not ANSI_RE.search(res.stdout)
    assert "Usage:" in res.stdout
    assert "Ejemplos:" in res.stdout
    assert "Codigos de salida:" in res.stdout

    if cmd_path in GROUP_PATHS and "Commands:" in res.stdout:
        commands_block = res.stdout.split("Commands:", 1)[1].split("Ejemplos:", 1)[0]
        assert "..." not in commands_block, f"Truncamiento en {cmd_path}: {commands_block}"


@pytest.mark.parametrize("cmd_path", GROUP_PATHS)
def test_bare_group_shows_help_exit_zero(cmd_path: list[str]) -> None:
    runner = CliRunner()
    res = runner.invoke(app, cmd_path)
    assert res.exit_code == 0
    assert "Usage:" in res.stdout
    assert "Commands:" in res.stdout


@pytest.mark.parametrize(
    "bad_args",
    [
        ["compliance", "check-tx"],
        ["ley", "leer", "lfpiorpi"],
        ["sync", "rulepack"],
        ["--bandera-falsa"],
        ["compliance", "check-tx", "--falsa"],
        ["comando-inexistente"],
        ["compliance", "inexistente"],
    ],
)
def test_usage_errors_exit_3_never_2(bad_args: list[str]) -> None:
    runner = CliRunner()
    res = runner.invoke(app, bad_args)
    assert res.exit_code == 3, f"{bad_args} salio con {res.exit_code}: {res.output}"
    assert "Error:" in res.output
    assert "-h" in res.output or "--help" in res.output

    proc = subprocess.run(
        [sys.executable, "-m", "glosador_cli.app", *bad_args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 3


def test_help_and_invalid_format_in_subprocess() -> None:
    for args in (["--help"], ["-h"], ["compliance", "--help"], ["sync", "lists", "-h"]):
        proc = subprocess.run(
            [sys.executable, "-m", "glosador_cli.app", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0
        assert "Usage:" in proc.stdout

    bad_fmt = subprocess.run(
        [sys.executable, "-m", "glosador_cli.app", "schema", "--format", "xml"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert bad_fmt.returncode == 3
    assert json.loads(bad_fmt.stdout)["code"] == "INVALID_INPUT"


def test_check_fiscal_cli_stance_option(tmp_path: Path) -> None:
    runner = CliRunner()
    condo_file = tmp_path / "condo.json"
    condo_file.write_text(
        json.dumps({
            "fecha": "2026-12-05",
            "valor_terreno_mxn": 1000000,
            "valor_construccion_habitacional_mxn": 4500000,
            "valor_construccion_comercial_mxn": 1500000,
            "monto_efectivo_mxn": 0,
            "es_condo_hotel": True,
        }),
        encoding="utf-8",
    )

    cons = runner.invoke(
        app, ["compliance", "check-fiscal", "--input", str(condo_file), "--stance", "conservadora"]
    )
    assert cons.exit_code == 2
    assert json.loads(cons.stdout)["calc"]["iva_mxn"] == 960000.0

    lit = runner.invoke(
        app, ["compliance", "check-fiscal", "--input", str(condo_file), "--stance", "literal"]
    )
    assert lit.exit_code == 2
    assert json.loads(lit.stdout)["calc"]["iva_mxn"] == 240000.0

    mixto = runner.invoke(
        app,
        ["compliance", "check-fiscal", "--input", str(EXAMPLES / "tx_fiscal_mixto.json"), "--stance", "literal"],
    )
    assert mixto.exit_code == 2
    assert json.loads(mixto.stdout)["code"] == "FISCAL_EFECTIVO_NO_DEDUCIBLE"
