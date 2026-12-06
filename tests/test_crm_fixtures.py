"""Valida la base sintetica de 10 clientes inmobiliarios dificiles contra lex_core."""

from __future__ import annotations

import json
from pathlib import Path

from lex_core import FiscalInput, TxInput, check_fiscal, check_tx, load_rulepack

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "examples" / "crm_clientes_dificiles.json"


def test_crm_clientes_dificiles_against_lex_core() -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert data["synthetic_fixture"] is True
    assert "FICTICIOS" in data["disclaimer"]

    clientes = data["clientes"]
    assert len(clientes) == 10
    ids = [c["id"] for c in clientes]
    assert ids == [f"CLI-{i:02d}" for i in range(1, 11)]

    rp = load_rulepack()

    for c in clientes:
        canario = c["canario_interpretativo"]
        assert canario["id"]
        assert canario["postura_conservadora"]
        assert canario["postura_literal"]
        assert len(canario["fund"]) >= 1
        assert all(f["doc"] and f["art"] and f["dof"] for f in canario["fund"])

        tx = TxInput.model_validate(c["tx_input"])
        d_tx = check_tx(tx, rp)
        assert d_tx.hso is True
        assert d_tx.code == c["esperado_fase1"]["tx_code"], c["id"]
        assert (0 if d_tx.ok else 2) == c["esperado_fase1"]["tx_exit"], c["id"]

        if "fiscal_input" in c:
            fi = FiscalInput.model_validate(c["fiscal_input"])
            d_fi = check_fiscal(fi, rp)
            assert d_fi.hso is True
            assert d_fi.code == c["esperado_fase1"]["fiscal_code"], c["id"]
            assert (0 if d_fi.ok else 2) == c["esperado_fase1"]["fiscal_exit"], c["id"]
