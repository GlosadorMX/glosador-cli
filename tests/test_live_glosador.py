"""Prueba en vivo contra https://mcp.glosador.com.mx (requiere GLOSADOR_API_KEY)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from glosador_cli.mcp_client import GlosadorMcpClient, _read_dotenv_key

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    not (os.getenv("GLOSADOR_API_KEY") or _read_dotenv_key()),
    reason="GLOSADOR_API_KEY no definida ni en entorno ni en .env",
)


def _run_live(args: list[str]) -> str:
    res = subprocess.run(
        [sys.executable, "-m", "glosador_cli.app", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout.strip()


def test_live_ley_and_dof_vs_mcp() -> None:
    cli_buscar = _run_live(["ley", "buscar", "LFPIORPI", "--limit", "1"])
    cli_est = _run_live(["ley", "estructura", "lfpiorpi", "--limit", "3"])
    cli_leer = _run_live(["ley", "leer", "lfpiorpi", "--art", "32"])
    cli_batch = _run_live(["ley", "leer-batch", "lfpiorpi:32", "cff:69-B"])
    cli_dof = _run_live(["dof", "consultar", "UMA 2026", "--limit", "2"])
    cli_juris = _run_live(["juris", "consultar", "interés jurídico", "--limit", "2"])
    cli_bib = _run_live(["biblioteca", "consultar", "--recurso", "carpetas", "--limit", "3"])
    cli_radar = _run_live(["radar", "consultar", "--limit", "2"])
    cli_planes = _run_live(["cuenta", "planes"])

    assert json.loads(cli_buscar)["items"][0]["doc"] == "lfpiorpi"
    est_data = json.loads(cli_est)
    assert est_data["doc"] == "lfpiorpi"
    assert est_data["items"] and est_data["items"][0].get("titulo")
    assert json.loads(cli_leer)["citable"] is True
    assert json.loads(cli_batch)["exitosas"] >= 2
    assert json.loads(cli_dof)["ok"] is True
    juris_data = json.loads(cli_juris)
    assert juris_data["ok"] is True
    if juris_data.get("items"):
        j0 = juris_data["items"][0]
        if "materia" in j0:
            assert isinstance(j0["materia"], list)
        if "snippet" in j0:
            assert "<b>" not in j0["snippet"]
    assert json.loads(cli_bib)["ok"] is True
    assert json.loads(cli_radar)["ok"] is True
    assert json.loads(cli_planes)["items"]

    with GlosadorMcpClient() as client:
        raw_buscar = json.dumps(client.call_tool("ley_buscar", {"query": "LFPIORPI"}), ensure_ascii=False)
        raw_leer = json.dumps(client.call_tool("ley_leer", {"documento": "lfpiorpi", "articulo": "32"}), ensure_ascii=False)
        raw_est = json.dumps(client.call_tool("ley_leer", {"documento": "lfpiorpi"}), ensure_ascii=False)

    assert len(cli_buscar) < len(raw_buscar)
    assert len(cli_leer) < len(raw_leer)
    assert len(cli_est) < len(raw_est)
