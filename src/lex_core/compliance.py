"""Motor determinista local de compliance inmobiliario (PLD/FT y Fiscal)."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from lex_core.models import (
    Dictamen,
    FiscalInput,
    Fundamento,
    InterpretiveFork,
    Rulepack,
    TxInput,
)
from lex_core.rulepack import assert_vigente

_Q2 = Decimal("0.01")


def _q2(value: Decimal) -> float:
    return float(value.quantize(_Q2, rounding=ROUND_HALF_UP))


def _subtract_months(d: date, months: int) -> date:
    """Resta meses calendario exactos ajustando al ultimo dia valido del mes."""
    total_months = d.year * 12 + (d.month - 1) - months
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _dedup_fund(items: list[Fundamento]) -> list[Fundamento]:
    seen: set[tuple[str, str, str]] = set()
    out: list[Fundamento] = []
    for item in items:
        key = (item.doc, item.art, item.dof)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def check_tx(tx: TxInput, rp: Rulepack) -> Dictamen:
    """Evalua umbral LFPIORPI (8,025 UMA), acumulacion 6M y tope de efectivo."""
    assert_vigente(rp, tx.fecha)

    ventana_inicio = _subtract_months(tx.fecha, rp.pld.ventana_acumulacion_meses)
    in_window = [h for h in tx.historial if ventana_inicio <= h.fecha <= tx.fecha]

    acumulado_6m_mxn = tx.monto_mxn + sum((h.monto_mxn for h in in_window), Decimal("0"))
    efectivo_acumulado_mxn = (
        tx.monto_mxn if tx.medio_pago == "efectivo" else Decimal("0")
    ) + sum((h.monto_mxn for h in in_window if h.medio_pago == "efectivo"), Decimal("0"))

    umbral_aviso_mxn = Decimal(rp.pld.umbral_aviso_uma) * rp.uma_mxn
    tope_efectivo_mxn = Decimal(rp.pld.tope_efectivo_inmuebles_uma) * rp.uma_mxn

    fund_aviso = (
        rp.pld.fund_aviso_v_bis
        if tx.tipo_actividad == "recepcion_recursos_desarrollo"
        else rp.pld.fund_aviso_v
    )

    cash_blocked = tx.medio_pago == "efectivo" and (
        tx.monto_mxn >= tope_efectivo_mxn or efectivo_acumulado_mxn >= tope_efectivo_mxn
    )
    single_aviso = tx.monto_mxn >= umbral_aviso_mxn
    accum_aviso = (not single_aviso) and (acumulado_6m_mxn >= umbral_aviso_mxn)

    funds: list[Fundamento] = []
    acts: list[str] = []

    if cash_blocked:
        ok, sev, code = False, "BLOCK", "PLD_EFECTIVO_PROHIBIDO"
        funds.extend([rp.pld.fund_efectivo, rp.uma_fund])
        acts.append(
            "Rechazar pago en efectivo que iguala o supera 8,025 UMA "
            f"(${_q2(tope_efectivo_mxn):,.2f} MXN); exigir instrumento bancario."
        )
        if single_aviso or accum_aviso:
            funds.append(fund_aviso)
            if accum_aviso:
                funds.append(rp.pld.fund_acumulacion)
            acts.append(
                "Turnar a Oficial de Cumplimiento para integrar expediente KYC y "
                "evaluar Aviso ante la UIF."
            )
    elif single_aviso:
        ok, sev, code = False, "WARN", "PLD_AVISO_REQUERIDO"
        funds.extend([fund_aviso, rp.uma_fund])
        acts.append(
            "Integrar expediente KYC completo y presentar Aviso UIF por "
            f"operacion >= {rp.pld.umbral_aviso_uma} UMA (${_q2(umbral_aviso_mxn):,.2f} MXN)."
        )
    elif accum_aviso:
        ok, sev, code = False, "WARN", "PLD_ACUMULACION_6M"
        funds.extend([fund_aviso, rp.pld.fund_acumulacion, rp.uma_fund])
        acts.append(
            "Acumulacion en ventana movil de 6 meses alcanza umbral UIF "
            f"(>= {rp.pld.umbral_aviso_uma} UMA); integrar KYC y presentar Aviso."
        )
    else:
        ok, sev, code = True, "INFO", "ALLOWED"
        funds.extend([fund_aviso, rp.uma_fund])
        acts.append(
            "Debajo del umbral de Aviso; conservar identificacion y seguimiento "
            "para ventana movil de 6 meses."
        )

    return Dictamen(
        ok=ok,
        code=code,
        sev=sev,
        fund=_dedup_fund(funds),
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc={
            "uma_mxn": _q2(rp.uma_mxn),
            "umbral_aviso_mxn": _q2(umbral_aviso_mxn),
            "tope_efectivo_mxn": _q2(tope_efectivo_mxn),
            "monto_mxn": _q2(tx.monto_mxn),
            "monto_uma": _q2(tx.monto_mxn / rp.uma_mxn),
            "acumulado_6m_mxn": _q2(acumulado_6m_mxn),
            "acumulado_6m_uma": _q2(acumulado_6m_mxn / rp.uma_mxn),
            "efectivo_acumulado_mxn": _q2(efectivo_acumulado_mxn),
            "ventana_inicio": ventana_inicio.isoformat(),
        },
    )


def check_fiscal(inp: FiscalInput, rp: Rulepack) -> Dictamen:
    """Evalua prorrateo basico de IVA inmobiliario, canario condo-hotel y efectivo LISR."""
    assert_vigente(rp, inp.fecha)

    condo_fork: list[InterpretiveFork] = []
    if inp.es_condo_hotel and inp.valor_construccion_habitacional_mxn > 0:
        iva_conservadora = (
            (inp.valor_construccion_comercial_mxn + inp.valor_construccion_habitacional_mxn)
            * rp.fiscal.tasa_iva_general
        ).quantize(_Q2, rounding=ROUND_HALF_UP)
        iva_literal = (
            inp.valor_construccion_comercial_mxn * rp.fiscal.tasa_iva_general
        ).quantize(_Q2, rounding=ROUND_HALF_UP)
        delta_iva = iva_conservadora - iva_literal
        condo_fork.append(
            InterpretiveFork(
                id="C-07",
                tema="Condo-hotel / fondo de rentas vacacionales (LIVA Art. 9 fracc. II)",
                postura_activa=inp.stance,
                alternativa=(
                    "Postura literal: exentar parte habitacional si la escritura la clasifica como casa habitacion."
                    if inp.stance == "conservadora"
                    else "Postura conservadora: gravar 16% por exclusion expresa de hoteles ante pool de rentas."
                ),
                impacto=f"delta_iva_mxn={float(delta_iva):.2f}",
            )
        )
        if inp.stance == "conservadora":
            base_exenta = inp.valor_terreno_mxn
            base_gravada = inp.valor_construccion_comercial_mxn + inp.valor_construccion_habitacional_mxn
        else:
            base_exenta = inp.valor_terreno_mxn + inp.valor_construccion_habitacional_mxn
            base_gravada = inp.valor_construccion_comercial_mxn
    else:
        base_exenta = inp.valor_terreno_mxn + inp.valor_construccion_habitacional_mxn
        base_gravada = inp.valor_construccion_comercial_mxn

    subtotal = base_exenta + base_gravada
    iva_mxn = (base_gravada * rp.fiscal.tasa_iva_general).quantize(_Q2, rounding=ROUND_HALF_UP)
    total_con_iva = subtotal + iva_mxn
    pct_gravado = ((base_gravada / subtotal) * Decimal("100")).quantize(
        _Q2, rounding=ROUND_HALF_UP
    )

    funds: list[Fundamento] = []
    if inp.valor_terreno_mxn > 0:
        funds.append(rp.fiscal.fund_iva_suelo_exento)
    if inp.valor_construccion_habitacional_mxn > 0:
        funds.append(rp.fiscal.fund_iva_casa_habitacion)
    if inp.valor_construccion_comercial_mxn > 0 or (inp.es_condo_hotel and inp.stance == "conservadora"):
        funds.append(rp.fiscal.fund_iva_general)

    acts: list[str] = []
    if inp.monto_efectivo_mxn > rp.fiscal.efectivo_informativa_mxn:
        ok, sev, code = False, "WARN", "FISCAL_INFORMATIVA_100K"
        funds.extend([rp.fiscal.fund_efectivo_100k, rp.fiscal.fund_efectivo_2k])
        acts.append(
            "Efectivo > $100,000.00 MXN: presentar declaracion informativa SAT a mas "
            "tardar el dia 17 del mes inmediato posterior."
        )
        acts.append(
            "Efectivo > $2,000.00 MXN: gasto no deducible para el pagador sin "
            "instrumento bancario autorizado."
        )
    elif inp.monto_efectivo_mxn > rp.fiscal.efectivo_deducibilidad_mxn:
        ok, sev, code = False, "WARN", "FISCAL_EFECTIVO_NO_DEDUCIBLE"
        funds.append(rp.fiscal.fund_efectivo_2k)
        acts.append(
            "Efectivo > $2,000.00 MXN: advertir riesgo de no deducibilidad para el "
            "pagador; sugerir transferencia electronica."
        )
    elif condo_fork:
        ok, sev, code = False, "WARN", "FISCAL_CANARIO_CONDO_HOTEL"
    else:
        ok, sev, code = True, "INFO", "ALLOWED"
        acts.append(
            "Prorrateo de IVA calculado y pago en efectivo dentro de limites fiscales."
        )

    if condo_fork:
        acts.append(
            "Canario C-07 (Condo-Hotel): revisar contrato de operacion/pool de rentas bajo LIVA Art. 9 fracc. II."
        )

    return Dictamen(
        ok=ok,
        code=code,
        sev=sev,
        fund=_dedup_fund(funds),
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc={
            "base_exenta_mxn": _q2(base_exenta),
            "base_gravada_mxn": _q2(base_gravada),
            "iva_mxn": _q2(iva_mxn),
            "total_con_iva_mxn": _q2(total_con_iva),
            "pct_gravado": _q2(pct_gravado),
            "monto_efectivo_mxn": _q2(inp.monto_efectivo_mxn),
        },
        forks=condo_fork,
    )
