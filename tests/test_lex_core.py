"""Pruebas unitarias deterministas de lex_core (0% IA, 0 red)."""

from datetime import date
from decimal import Decimal

import pytest

from lex_core import (
    FiscalInput,
    RulepackStaleError,
    TxInput,
    TxPrevio,
    check_fiscal,
    check_tx,
    load_rulepack,
)


def _assert_contract(d, rp_version: str) -> None:
    assert d.hso is True
    assert d.rp == rp_version
    assert d.disclaimer.strip() != ""
    assert len(d.fund) >= 1
    assert all(f.doc and f.art and f.dof for f in d.fund)


def test_uma_boundary_exact() -> None:
    rp = load_rulepack()
    # 8,024.99 * 117.31 = 941,411.5769 -> por debajo del umbral
    below = check_tx(
        TxInput(fecha=date(2026, 12, 5), monto_mxn=Decimal("941411.58")),
        rp,
    )
    assert below.ok is True
    assert below.code == "ALLOWED"
    assert below.sev == "INFO"
    _assert_contract(below, rp.version)

    # 8,025.00 * 117.31 = 941,412.75 -> iguala el umbral -> aviso requerido
    at_threshold = check_tx(
        TxInput(fecha=date(2026, 12, 5), monto_mxn=Decimal("941412.75")),
        rp,
    )
    assert at_threshold.ok is False
    assert at_threshold.code == "PLD_AVISO_REQUERIDO"
    assert at_threshold.sev == "WARN"
    assert any(f.doc == "lfpiorpi" and f.art == "17 fracc. V" for f in at_threshold.fund)
    _assert_contract(at_threshold, rp.version)


def test_rolling_window_6m() -> None:
    rp = load_rulepack()
    # 2026-06-05 queda exactamente dentro de 6 meses hacia atras desde 2026-12-05
    inside = check_tx(
        TxInput(
            fecha=date(2026, 12, 5),
            monto_mxn=Decimal("450000.00"),
            historial=[TxPrevio(fecha=date(2026, 6, 5), monto_mxn=Decimal("500000.00"))],
        ),
        rp,
    )
    assert inside.ok is False
    assert inside.code == "PLD_ACUMULACION_6M"
    assert any("penultimo" in f.art for f in inside.fund)
    _assert_contract(inside, rp.version)

    # 2026-06-04 queda fuera de la ventana de 6 meses
    outside = check_tx(
        TxInput(
            fecha=date(2026, 12, 5),
            monto_mxn=Decimal("450000.00"),
            historial=[TxPrevio(fecha=date(2026, 6, 4), monto_mxn=Decimal("500000.00"))],
        ),
        rp,
    )
    assert outside.ok is True
    assert outside.code == "ALLOWED"


def test_cash_cap_art32_and_v_bis() -> None:
    rp = load_rulepack()
    blocked = check_tx(
        TxInput(
            fecha=date(2026, 12, 5),
            monto_mxn=Decimal("941412.75"),
            medio_pago="efectivo",
            tipo_actividad="recepcion_recursos_desarrollo",
        ),
        rp,
    )
    assert blocked.ok is False
    assert blocked.code == "PLD_EFECTIVO_PROHIBIDO"
    assert blocked.sev == "BLOCK"
    arts = {f.art for f in blocked.fund}
    assert "32 fracc. I" in arts
    assert "17 fracc. V Bis" in arts
    _assert_contract(blocked, rp.version)


def test_fiscal_prorrateo_and_cash_tiers() -> None:
    rp = load_rulepack()
    clean = check_fiscal(
        FiscalInput(
            fecha=date(2026, 12, 5),
            valor_terreno_mxn=Decimal("1000000"),
            valor_construccion_habitacional_mxn=Decimal("2000000"),
            valor_construccion_comercial_mxn=Decimal("1000000"),
            monto_efectivo_mxn=Decimal("2000"),
        ),
        rp,
    )
    assert clean.ok is True
    assert clean.code == "ALLOWED"
    assert clean.calc["base_exenta_mxn"] == 3000000.0
    assert clean.calc["base_gravada_mxn"] == 1000000.0
    assert clean.calc["iva_mxn"] == 160000.0
    assert clean.calc["pct_gravado"] == 25.0
    _assert_contract(clean, rp.version)

    warn_2k = check_fiscal(
        FiscalInput(
            fecha=date(2026, 12, 5),
            valor_construccion_comercial_mxn=Decimal("500000"),
            monto_efectivo_mxn=Decimal("2000.01"),
        ),
        rp,
    )
    assert warn_2k.ok is False
    assert warn_2k.code == "FISCAL_EFECTIVO_NO_DEDUCIBLE"

    warn_100k = check_fiscal(
        FiscalInput(
            fecha=date(2026, 12, 5),
            valor_construccion_habitacional_mxn=Decimal("500000"),
            monto_efectivo_mxn=Decimal("100000.01"),
        ),
        rp,
    )
    assert warn_100k.ok is False
    assert warn_100k.code == "FISCAL_INFORMATIVA_100K"
    assert any(f.doc == "lisr" and "76" in f.art for f in warn_100k.fund)


def test_rulepack_stale_raises() -> None:
    rp = load_rulepack()
    with pytest.raises(RulepackStaleError):
        check_tx(TxInput(fecha=date(2027, 2, 1), monto_mxn=Decimal("1000")), rp)
    with pytest.raises(RulepackStaleError):
        check_tx(TxInput(fecha=date(2026, 11, 30), monto_mxn=Decimal("1000")), rp)
