"""Verifica aislamiento total de red y ausencia de httpx/PII en compliance."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

from typer.testing import CliRunner

from glosador_cli.app import app

ROOT = Path(__file__).resolve().parents[1]


def test_compliance_runs_without_httpx_or_network(monkeypatch) -> None:
    # Forzar fallo inmediato si cualquier codigo intenta abrir un socket.
    def _deny_socket(*args, **kwargs):
        raise RuntimeError("Red bloqueada: compliance no debe abrir sockets")

    monkeypatch.setattr(socket, "socket", _deny_socket)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)

    runner = CliRunner()
    res_tx = runner.invoke(
        app,
        ["compliance", "check-tx", "--input", str(ROOT / "examples" / "tx_apartado.json")],
    )
    assert res_tx.exit_code == 2
    assert json.loads(res_tx.stdout)["code"] == "PLD_ACUMULACION_6M"

    res_fiscal = runner.invoke(
        app,
        [
            "compliance",
            "check-fiscal",
            "--input",
            str(ROOT / "examples" / "tx_fiscal_mixto.json"),
        ],
    )
    assert res_fiscal.exit_code == 2
    assert json.loads(res_fiscal.stdout)["code"] == "FISCAL_EFECTIVO_NO_DEDUCIBLE"

    assert "httpx" not in sys.modules
    assert "glosador_cli.mcp_client" not in sys.modules
