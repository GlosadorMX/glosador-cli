"""Especificacion determinista de obligaciones (Rules-as-Code) con pines normativos y deriva."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable, Literal, Mapping, Sequence

from lex_core.calendar_mx import default_sat_uif_calendar
from lex_core.parameters import ParameterNotAvailableError, resolve_param, resolve_tariff

ObligationStatus = Literal[
    "EXEMPT",
    "NOT_APPLICABLE",
    "BELOW_THRESHOLD",
    "THRESHOLD_WARNING",
    "DUE",
    "FORBIDDEN",
    "HOLD_FUENTE_EN_COTEJO",
    "HOLD_NORM_DRIFT",
]


@dataclass(frozen=True)
class NormPin:
    """Ancla inmutable al texto oficial de un precepto en Glosador."""

    doc_id: str
    record_num: str
    version_sha256: str


@dataclass(frozen=True)
class ObligationVerdict:
    obligation_id: str
    applies: bool
    status: ObligationStatus
    amount_due_mxn: Decimal | None
    threshold_mxn: Decimal | None
    due_date: date | None
    formula_trace: str
    norm_pins: tuple[NormPin, ...]
    param_pins: dict[str, Any] = field(default_factory=dict)
    drift_details: list[dict[str, str]] = field(default_factory=list)


EvaluatorFn = Callable[[Mapping[str, Any], Mapping[str, Any], date, "ObligationSpec"], ObligationVerdict]


@dataclass(frozen=True)
class ObligationSpec:
    obligation_id: str
    title: str
    norm_dependencies: tuple[NormPin, ...]
    param_dependencies: tuple[str, ...]
    calendar_id: str
    evaluator: EvaluatorFn


def _money_q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"))


def _eval_pld_inmuebles_aviso(
    facts: Mapping[str, Any],
    param_snapshot: Mapping[str, Any],
    as_of_date: date,
    spec: ObligationSpec,
) -> ObligationVerdict:
    uma = resolve_param(param_snapshot, "UMA_DIARIA", as_of_date)
    threshold = _money_q(Decimal("8025") * uma.value)
    monto = Decimal(str(facts.get("monto_mxn") or "0"))
    historial = Decimal(str(facts.get("acumulado_6m_mxn") or monto))
    total = _money_q(max(monto, historial))
    alert_pct = Decimal(str(facts.get("internal_alert_pct") or "100"))
    early_threshold = _money_q(threshold * alert_pct / Decimal("100"))

    cal = default_sat_uif_calendar()
    due = cal.uif_monthly_due_date(as_of_date)

    if total >= threshold:
        status: ObligationStatus = "DUE"
        applies = True
    elif alert_pct < Decimal("100") and total >= early_threshold:
        status = "THRESHOLD_WARNING"
        applies = True
    else:
        status = "BELOW_THRESHOLD"
        applies = False

    trace = (
        f"8,025 x ${uma.value} UMA ({uma.dof_pub_id or uma.effective_from.isoformat()}) = ${threshold} MXN; "
        f"acumulado_evaluado=${total} MXN"
    )
    return ObligationVerdict(
        obligation_id=spec.obligation_id,
        applies=applies,
        status=status,
        amount_due_mxn=None,
        threshold_mxn=threshold,
        due_date=due if status == "DUE" else None,
        formula_trace=trace,
        norm_pins=spec.norm_dependencies,
        param_pins={
            "UMA_DIARIA": str(uma.value),
            "UMA_effective_from": uma.effective_from.isoformat(),
            "dof_pub_id": uma.dof_pub_id,
        },
    )


def _eval_pld_inmuebles_efectivo(
    facts: Mapping[str, Any],
    param_snapshot: Mapping[str, Any],
    as_of_date: date,
    spec: ObligationSpec,
) -> ObligationVerdict:
    uma = resolve_param(param_snapshot, "UMA_DIARIA", as_of_date)
    cap = _money_q(Decimal("8025") * uma.value)
    medio = str(facts.get("medio_pago") or "transferencia").strip().lower()
    monto = _money_q(Decimal(str(facts.get("monto_efectivo_mxn") or (facts.get("monto_mxn") if medio == "efectivo" else "0") or "0")))

    if monto <= Decimal("0.00"):
        return ObligationVerdict(
            obligation_id=spec.obligation_id,
            applies=False,
            status="NOT_APPLICABLE",
            amount_due_mxn=None,
            threshold_mxn=cap,
            due_date=None,
            formula_trace=f"Pago sin efectivo frente a tope Art. 32 fr. I LFPIORPI (${cap} MXN).",
            norm_pins=spec.norm_dependencies,
            param_pins={"UMA_DIARIA": str(uma.value)},
        )

    if monto > cap:
        status: ObligationStatus = "FORBIDDEN"
        applies = True
    else:
        status = "BELOW_THRESHOLD"
        applies = False

    return ObligationVerdict(
        obligation_id=spec.obligation_id,
        applies=applies,
        status=status,
        amount_due_mxn=None,
        threshold_mxn=cap,
        due_date=None,
        formula_trace=f"Efectivo ${monto} MXN vs. tope 8,025 UMA x ${uma.value} = ${cap} MXN (Art. 32 fr. I LFPIORPI).",
        norm_pins=spec.norm_dependencies,
        param_pins={"UMA_DIARIA": str(uma.value), "dof_pub_id": uma.dof_pub_id},
    )


def _eval_cff_opinion_32d(
    facts: Mapping[str, Any],
    param_snapshot: Mapping[str, Any],  # noqa: ARG001
    as_of_date: date,  # noqa: ARG001
    spec: ObligationSpec,
) -> ObligationVerdict:
    monto = _money_q(Decimal(str(facts.get("monto_contrato_mxn") or facts.get("monto_mxn") or "0")))
    es_ente_publico = bool(facts.get("es_ente_publico", True))
    threshold = Decimal("300000.00")

    if not es_ente_publico:
        return ObligationVerdict(
            obligation_id=spec.obligation_id,
            applies=False,
            status="EXEMPT",
            amount_due_mxn=None,
            threshold_mxn=threshold,
            due_date=None,
            formula_trace="Contratacion entre particulares sin recursos publicos ni ente obligado Art. 32-D CFF.",
            norm_pins=spec.norm_dependencies,
        )

    applies = monto > threshold
    status: ObligationStatus = "DUE" if applies else "BELOW_THRESHOLD"
    return ObligationVerdict(
        obligation_id=spec.obligation_id,
        applies=applies,
        status=status,
        amount_due_mxn=None,
        threshold_mxn=threshold,
        due_date=None,
        formula_trace=f"Contrato publico ${monto} MXN {'>' if applies else '<='} ${threshold} MXN (Art. 32-D parr. 1° CFF).",
        norm_pins=spec.norm_dependencies,
    )


def _eval_lisr_efectivo_deducibilidad(
    facts: Mapping[str, Any],
    param_snapshot: Mapping[str, Any],  # noqa: ARG001
    as_of_date: date,  # noqa: ARG001
    spec: ObligationSpec,
) -> ObligationVerdict:
    medio = str(facts.get("medio_pago") or "efectivo").strip().lower()
    monto = _money_q(Decimal(str(facts.get("monto_efectivo_mxn") or facts.get("monto_mxn") or "0")))
    combustible = bool(facts.get("es_combustible", False))
    threshold = Decimal("2000.00")

    if medio != "efectivo" or monto == Decimal("0.00"):
        return ObligationVerdict(
            obligation_id=spec.obligation_id,
            applies=False,
            status="NOT_APPLICABLE",
            amount_due_mxn=None,
            threshold_mxn=threshold,
            due_date=None,
            formula_trace="Erogacion mediante sistema financiero; cumple requisito formal de medio de pago Art. 27 fr. III LISR.",
            norm_pins=spec.norm_dependencies,
        )

    blocked = combustible or monto > threshold
    return ObligationVerdict(
        obligation_id=spec.obligation_id,
        applies=blocked,
        status="FORBIDDEN" if blocked else "BELOW_THRESHOLD",
        amount_due_mxn=None,
        threshold_mxn=threshold,
        due_date=None,
        formula_trace=(
            f"Combustible en efectivo no deducible desde $0.01 (Art. 27 fr. III LISR)."
            if combustible
            else f"Efectivo ${monto} MXN vs. tope deducibilidad $2,000.00 MXN (Art. 27 fr. III LISR)."
        ),
        norm_pins=spec.norm_dependencies,
    )


def _eval_lfd_cuota_vigente(
    facts: Mapping[str, Any],
    param_snapshot: Mapping[str, Any],
    as_of_date: date,
    spec: ObligationSpec,
) -> ObligationVerdict:
    schedule_id = str(facts.get("schedule_id") or "lfd")
    concept_key = str(facts.get("concept_key") or "").strip()
    if not concept_key:
        raise ValueError("Se requiere 'concept_key' para evaluar cuota LFD.")
    if facts.get("exento_ente_publico"):
        return ObligationVerdict(
            obligation_id=spec.obligation_id,
            applies=False,
            status="EXEMPT",
            amount_due_mxn=Decimal("0.00"),
            threshold_mxn=None,
            due_date=None,
            formula_trace="Supuesto exento por disposicion expresa de la LFD.",
            norm_pins=spec.norm_dependencies,
        )

    res = resolve_tariff(param_snapshot, schedule_id, concept_key, as_of_date)
    if res.status == "HOLD_FUENTE_EN_COTEJO" or res.amount_mxn is None:
        return ObligationVerdict(
            obligation_id=spec.obligation_id,
            applies=True,
            status="HOLD_FUENTE_EN_COTEJO",
            amount_due_mxn=None,
            threshold_mxn=None,
            due_date=None,
            formula_trace=f"{concept_key}: {res.note}",
            norm_pins=spec.norm_dependencies,
            param_pins={"schedule_id": schedule_id, "concept_key": concept_key},
        )

    cantidad = Decimal(str(facts.get("cantidad") or "1"))
    reduccion_pct = Decimal(str(facts.get("reduccion_pct") or "0"))
    bruto = res.amount_mxn * cantidad
    neto = _money_q(bruto * (Decimal("100") - reduccion_pct) / Decimal("100"))
    return ObligationVerdict(
        obligation_id=spec.obligation_id,
        applies=True,
        status="DUE",
        amount_due_mxn=neto,
        threshold_mxn=None,
        due_date=None,
        formula_trace=(
            f"Cuota {concept_key} (${res.amount_mxn} {res.unit}) x {cantidad} "
            f"- {reduccion_pct}% reduccion = ${neto} MXN ({res.fund_ref})"
        ),
        norm_pins=spec.norm_dependencies,
        param_pins={
            "schedule_id": schedule_id,
            "concept_key": concept_key,
            "cuota_unitaria_mxn": str(res.amount_mxn),
            "dof_pub_id": res.dof_pub_id,
        },
    )


OBLIGATION_REGISTRY: dict[str, ObligationSpec] = {
    "mx.pld.inmuebles.aviso_uif": ObligationSpec(
        obligation_id="mx.pld.inmuebles.aviso_uif",
        title="Aviso de Actividad Vulnerable — Transmision o constitucion de derechos reales sobre inmuebles",
        norm_dependencies=(
            NormPin(doc_id="lfpiorpi", record_num="17", version_sha256="lfpiorpi:17_V@2025-07-16"),
            NormPin(doc_id="lfpiorpi", record_num="32", version_sha256="lfpiorpi:32@2025-07-16"),
        ),
        param_dependencies=("UMA_DIARIA",),
        calendar_id="sat_uif_habiles",
        evaluator=_eval_pld_inmuebles_aviso,
    ),
    "mx.pld.inmuebles.efectivo_tope": ObligationSpec(
        obligation_id="mx.pld.inmuebles.efectivo_tope",
        title="Prohibicion de uso de efectivo por encima de 8,025 UMA en inmuebles",
        norm_dependencies=(
            NormPin(doc_id="lfpiorpi", record_num="32", version_sha256="lfpiorpi:32@2025-07-16"),
        ),
        param_dependencies=("UMA_DIARIA",),
        calendar_id="sat_uif_habiles",
        evaluator=_eval_pld_inmuebles_efectivo,
    ),
    "mx.cff.opinion_32d": ObligationSpec(
        obligation_id="mx.cff.opinion_32d",
        title="Opinion de cumplimiento de obligaciones fiscales (Art. 32-D CFF > $300,000 MXN)",
        norm_dependencies=(
            NormPin(doc_id="cff", record_num="32-D", version_sha256="cff:32-D@2026-04-09"),
        ),
        param_dependencies=(),
        calendar_id="cff_12_habiles",
        evaluator=_eval_cff_opinion_32d,
    ),
    "mx.lisr.efectivo.deducibilidad": ObligationSpec(
        obligation_id="mx.lisr.efectivo.deducibilidad",
        title="Requisito de pago distinto al efectivo > $2,000 MXN (Art. 27 fr. III LISR)",
        norm_dependencies=(
            NormPin(doc_id="lisr", record_num="27", version_sha256="lisr:27_III@2024-04-01"),
        ),
        param_dependencies=(),
        calendar_id="cff_12_habiles",
        evaluator=_eval_lisr_efectivo_deducibilidad,
    ),
    "mx.lfd.cuota_vigente": ObligationSpec(
        obligation_id="mx.lfd.cuota_vigente",
        title="Cuota vigente de derecho federal (LFD + Anexo 19 RMF)",
        norm_dependencies=(
            NormPin(doc_id="lfd", record_num="1", version_sha256="lfd:1@2026-10-04"),
        ),
        param_dependencies=(),
        calendar_id="cff_12_habiles",
        evaluator=_eval_lfd_cuota_vigente,
    ),
}


def evaluate_obligation(
    obligation_id: str,
    facts: Mapping[str, Any],
    parameter_snapshot: Mapping[str, Any],
    as_of_date: date | str,
    *,
    active_drifts: Sequence[Mapping[str, Any]] | None = None,
) -> ObligationVerdict:
    """Evalua una obligacion determinista y falla cerrado ante deriva normativa en vigor."""
    spec = OBLIGATION_REGISTRY.get(obligation_id)
    if spec is None:
        raise KeyError(f"Obligacion desconocida: {obligation_id!r}")
    eval_date = date.fromisoformat(as_of_date) if isinstance(as_of_date, str) else as_of_date

    # Verificar si alguno de los NormPin tiene deriva activa vigente a `eval_date`.
    if active_drifts:
        pin_keys = {(p.doc_id, p.record_num, p.version_sha256) for p in spec.norm_dependencies}
        matched_drifts: list[dict[str, str]] = []
        for d in active_drifts:
            d_doc = str(d.get("doc_id") or "")
            d_rec = str(d.get("record_num") or "")
            d_exp = str(d.get("expected_sha256") or "")
            d_act = str(d.get("actual_sha256") or "")
            eff_raw = d.get("effective_date")
            eff_dt = date.fromisoformat(str(eff_raw)) if eff_raw else eval_date
            if any((doc == d_doc and rec == d_rec and (not d_exp or exp == d_exp) and d_act != exp) for doc, rec, exp in pin_keys):
                if eff_dt <= eval_date:
                    matched_drifts.append(
                        {
                            "doc_id": d_doc,
                            "record_num": d_rec,
                            "expected_sha256": d_exp,
                            "actual_sha256": d_act,
                            "effective_date": eff_dt.isoformat(),
                            "dof_pub_id": str(d.get("dof_pub_id") or ""),
                        }
                    )
        if matched_drifts:
            return ObligationVerdict(
                obligation_id=spec.obligation_id,
                applies=True,
                status="HOLD_NORM_DRIFT",
                amount_due_mxn=None,
                threshold_mxn=None,
                due_date=None,
                formula_trace=(
                    "Deriva normativa detectada en precepto anclado: el texto oficial cambio "
                    "y entro en vigor; recompilar NormPin antes de certificar."
                ),
                norm_pins=spec.norm_dependencies,
                drift_details=matched_drifts,
            )

    try:
        return spec.evaluator(facts, parameter_snapshot, eval_date, spec)
    except ParameterNotAvailableError:
        raise
