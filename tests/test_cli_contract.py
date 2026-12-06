"""Pruebas del contrato CLI en subproceso (non-TTY, JSON-min, exit codes, schema)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _run_cli(
    args: list[str], *, env_override: dict[str, str | None] | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("GLOSADOR_API_KEY", None)
    env["GLOSADOR_NO_DOTENV"] = "1"
    if env_override:
        for k, v in env_override.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, "-m", "glosador_cli.app", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_non_tty_json_min_and_flags(tmp_path: Path) -> None:
    tx_file = ROOT / "examples" / "tx_apartado.json"
    res = _run_cli(["compliance", "check-tx", "--input", str(tx_file)])
    assert res.returncode == 2
    assert not ANSI_RE.search(res.stdout)
    lines = res.stdout.strip().splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert data["ok"] is False
    assert data["code"] == "PLD_ACUMULACION_6M"
    assert data["hso"] is True
    assert data["rp"] == "2026.12.01"
    assert len(data["fund"]) >= 2

    # --fields filtra llaves top-level
    filtered = _run_cli(
        ["compliance", "check-tx", "--input", str(tx_file), "--fields", "ok,code,rp"]
    )
    assert filtered.returncode == 2
    assert json.loads(filtered.stdout) == {
        "ok": False,
        "code": "PLD_ACUMULACION_6M",
        "rp": "2026.12.01",
    }

    # --out escribe JSON completo y devuelve recibo corto
    out_file = tmp_path / "dictamen.json"
    saved = _run_cli(
        ["compliance", "check-tx", "--input", str(tx_file), "--out", str(out_file)]
    )
    assert saved.returncode == 2
    receipt = json.loads(saved.stdout)
    assert receipt["saved"] == str(out_file)
    assert receipt["code"] == "PLD_ACUMULACION_6M"
    full = json.loads(out_file.read_text(encoding="utf-8"))
    assert "calc" in full and "fund" in full


def test_exit_codes_clean_invalid_stale_and_auth(tmp_path: Path) -> None:
    clean_file = tmp_path / "clean.json"
    clean_file.write_text(
        json.dumps({"fecha": "2026-12-05", "monto_mxn": 100000}), encoding="utf-8"
    )
    assert _run_cli(["compliance", "check-tx", "--input", str(clean_file)]).returncode == 0

    # Input invalido -> 3
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("{no-json", encoding="utf-8")
    assert _run_cli(["compliance", "check-tx", "--input", str(bad_file)]).returncode == 3

    neg_file = tmp_path / "neg.json"
    neg_file.write_text(
        json.dumps({"fecha": "2026-12-05", "monto_mxn": -5}), encoding="utf-8"
    )
    assert _run_cli(["compliance", "check-tx", "--input", str(neg_file)]).returncode == 3

    # Rulepack vencido -> 4
    stale_file = tmp_path / "stale.json"
    stale_file.write_text(
        json.dumps({"fecha": "2027-02-01", "monto_mxn": 10000}), encoding="utf-8"
    )
    stale_res = _run_cli(["compliance", "check-tx", "--input", str(stale_file)])
    assert stale_res.returncode == 4
    assert json.loads(stale_res.stdout)["code"] == "RULEPACK_STALE"

    # Sin GLOSADOR_API_KEY en comandos remotos -> 5
    auth_res = _run_cli(["ley", "buscar", "LFPIORPI"])
    assert auth_res.returncode == 5
    assert json.loads(auth_res.stdout)["code"] == "AUTH_ERROR"


def test_progressive_schema_discovery() -> None:
    root_schema = _run_cli(["schema"])
    assert root_schema.returncode == 0
    cmds = json.loads(root_schema.stdout)["commands"]
    assert "compliance check-tx" in cmds
    assert "ley leer" in cmds

    tx_schema = _run_cli(["schema", "compliance", "check-tx"])
    assert tx_schema.returncode == 0
    parsed = json.loads(tx_schema.stdout)
    assert parsed["local_only"] is True
    assert "monto_mxn" in parsed["input_schema"]["properties"]
    assert "hso" in parsed["output_schema"]["properties"]

    bad_schema = _run_cli(["schema", "no", "existe"])
    assert bad_schema.returncode == 3
