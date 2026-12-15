"""Registro bitemporal de parametros dinamicos (UMA, UDI, SMG, INPC, FIX) y cuotas LFD."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping, Sequence

PARAMETER_SCHEMA_VERSION = "glosador.parameter_snapshot.v1"

KNOWN_SERIES_IDS: frozenset[str] = frozenset(
    {
        "UMA_DIARIA",
        "UMA_MENSUAL",
        "UMA_ANUAL",
        "UDI",
        "SMG_GENERAL",
        "SMG_ZLFN",
        "INPC",
        "TC_FIX_USD_MXN",
        "TIIE_28",
    }
)


class ParameterError(ValueError):
    """Error base al validar o resolver parametros bitemporales."""


class StaleSnapshotError(ParameterError):
    """Snapshot de parametros ausente o vencido respecto a max_age_hours."""


class ParameterNotAvailableError(ParameterError):
    """Serie o fecha sin ventana vigente en el corte de parametros."""


@dataclass(frozen=True)
class ParameterValue:
    series_id: str
    value: Decimal
    unit: str
    as_of_date: date
    effective_from: date
    effective_to: date | None
    published_at: str
    dof_pub_id: str | None
    source_sha256: str


@dataclass(frozen=True)
class TariffResolution:
    schedule_id: str
    concept_key: str
    status: str  # "EXACT" | "HOLD_FUENTE_EN_COTEJO"
    amount_mxn: Decimal | None
    unit: str
    as_of_date: date
    effective_from: date | None
    effective_to: date | None
    fund_ref: str
    dof_pub_id: str | None
    note: str = ""


def canonical_parameter_payload_hash(snapshot: Mapping[str, Any]) -> str:
    core = {
        "series": snapshot.get("series", {}),
        "tariffs": snapshot.get("tariffs", {}),
    }
    raw = json.dumps(core, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha384(raw).hexdigest()


def _parse_cdmx_dt(ts: Any, field_name: str) -> datetime:
    if not isinstance(ts, str) or not ts or ts.endswith("Z") or ts.endswith("+00:00"):
        raise ParameterError(f"{field_name} debe expresarse en horario CDMX (-06:00).")
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError as exc:
        raise ParameterError(f"{field_name} con formato ISO invalido: {ts!r}") from exc
    if dt.utcoffset() != timedelta(hours=-6):
        raise ParameterError(f"{field_name} requiere desplazamiento exacto -06:00.")
    return dt


def validate_parameter_snapshot(
    payload: Mapping[str, Any],
    *,
    trusted_roots: Mapping[str, Mapping[str, str]] | None = None,
    max_age_hours: float | None = None,
    now_cdmx: datetime | None = None,
) -> dict[str, Any]:
    """Valida contrato glosador.parameter_snapshot.v1, SHA-384, firma PQC opcional y TTL."""
    if not isinstance(payload, Mapping) or payload.get("schema_version") != PARAMETER_SCHEMA_VERSION:
        raise ParameterError(f"Se requiere {PARAMETER_SCHEMA_VERSION}.")

    version = payload.get("version")
    if not isinstance(version, str) or not version.strip() or "demo" in version.lower():
        raise ParameterError("version de parameter_snapshot invalida o sintetica.")

    gen_dt = _parse_cdmx_dt(payload.get("generated_at_cdmx"), "generated_at_cdmx")
    if max_age_hours is not None:
        ref_now = now_cdmx or datetime.now(gen_dt.tzinfo)
        if ref_now.utcoffset() != timedelta(hours=-6):
            raise ParameterError("now_cdmx debe estar en -06:00.")
        age_hours = (ref_now - gen_dt).total_seconds() / 3600.0
        if age_hours > float(max_age_hours):
            raise StaleSnapshotError(
                f"Corte de parametros vencido ({age_hours:.1f}h > {max_age_hours}h): sincroniza de nuevo."
            )

    series = payload.get("series")
    if not isinstance(series, Mapping) or not series:
        raise ParameterError("series debe ser un diccionario no vacio.")
    for sid, windows in series.items():
        if not isinstance(sid, str) or not isinstance(windows, Sequence) or not windows:
            raise ParameterError(f"Serie invalida o vacia: {sid!r}")
        for w in windows:
            if not isinstance(w, Mapping):
                raise ParameterError(f"Ventana invalida en {sid!r}")
            Decimal(str(w["value"]))
            date.fromisoformat(str(w["effective_from"]))
            if w.get("effective_to") is not None:
                date.fromisoformat(str(w["effective_to"]))

    tariffs = payload.get("tariffs", {})
    if not isinstance(tariffs, Mapping):
        raise ParameterError("tariffs debe ser un diccionario.")

    expected_sha384 = canonical_parameter_payload_hash(payload)
    declared_sha384 = str(payload.get("sha384") or "").strip().lower()
    if declared_sha384 != expected_sha384:
        raise ParameterError("No coincide el SHA-384 canonico de series/tariffs.")

    if trusted_roots is not None:
        seal = payload.get("seal")
        if not isinstance(seal, Mapping):
            raise ParameterError("Se solicito verificacion de raiz confiable pero falta bloque 'seal'.")
        from lex_core.crypto_seal import SealVerificationError, verify_operational_key_cert

        try:
            op_desc = verify_operational_key_cert(
                seal["key_cert"], trusted_roots, at_cdmx=str(payload["generated_at_cdmx"])
            )
            from lex_core.crypto_seal import _verify_op_digest

            _verify_op_digest(
                bytes.fromhex(expected_sha384),
                str(seal.get("ed25519_sig") or ""),
                str(seal.get("mldsa65_sig") or ""),
                op_desc,
            )
        except (KeyError, SealVerificationError) as exc:
            raise ParameterError(f"Firma PQC de parameter_snapshot invalida: {exc}") from exc

    return dict(payload)


def resolve_param(
    snapshot: Mapping[str, Any],
    series_id: str,
    as_of_date: date | str,
) -> ParameterValue:
    """Resuelve con Decimal exacto el valor vigente de una serie a fecha `as_of_date`."""
    target_date = date.fromisoformat(as_of_date) if isinstance(as_of_date, str) else as_of_date
    series = snapshot.get("series") or {}
    windows = series.get(series_id)
    if not isinstance(windows, Sequence):
        raise ParameterNotAvailableError(f"Serie no encontrada en corte: {series_id!r}")

    matches: list[tuple[date, Mapping[str, Any]]] = []
    for win in windows:
        eff_from = date.fromisoformat(str(win["effective_from"]))
        eff_to_raw = win.get("effective_to")
        eff_to = date.fromisoformat(str(eff_to_raw)) if eff_to_raw else None
        if eff_from <= target_date and (eff_to is None or target_date < eff_to):
            matches.append((eff_from, win))

    if not matches:
        raise ParameterNotAvailableError(
            f"Sin valor de {series_id} vigente para {target_date.isoformat()}."
        )
    matches.sort(key=lambda pair: pair[0], reverse=True)
    eff_from, chosen = matches[0]
    eff_to_raw = chosen.get("effective_to")
    return ParameterValue(
        series_id=series_id,
        value=Decimal(str(chosen["value"])),
        unit=str(chosen.get("unit") or "MXN"),
        as_of_date=target_date,
        effective_from=eff_from,
        effective_to=date.fromisoformat(str(eff_to_raw)) if eff_to_raw else None,
        published_at=str(chosen.get("published_at") or ""),
        dof_pub_id=(str(chosen["dof_pub_id"]) if chosen.get("dof_pub_id") else None),
        source_sha256=str(chosen.get("source_sha256") or ""),
    )


def resolve_tariff(
    snapshot: Mapping[str, Any],
    schedule_id: str,
    concept_key: str,
    as_of_date: date | str,
) -> TariffResolution:
    """Resuelve cuota LFD/Anexo 19 RMF; si la fraccion esta en HOLD, falla cerrado con HOLD_FUENTE_EN_COTEJO."""
    target_date = date.fromisoformat(as_of_date) if isinstance(as_of_date, str) else as_of_date
    tariffs = snapshot.get("tariffs") or {}
    rows = tariffs.get(schedule_id)
    if not isinstance(rows, Sequence):
        raise ParameterNotAvailableError(f"Tabulador no encontrado: {schedule_id!r}")

    candidates: list[tuple[date, Mapping[str, Any]]] = []
    for row in rows:
        if str(row.get("concept_key") or "") != concept_key:
            continue
        eff_from = date.fromisoformat(str(row["effective_from"]))
        eff_to_raw = row.get("effective_to")
        eff_to = date.fromisoformat(str(eff_to_raw)) if eff_to_raw else None
        if eff_from <= target_date and (eff_to is None or target_date < eff_to):
            candidates.append((eff_from, row))

    if not candidates:
        raise ParameterNotAvailableError(
            f"Concepto {concept_key!r} sin cuota en {schedule_id!r} para {target_date.isoformat()}."
        )
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    eff_from, chosen = candidates[0]
    eff_to_raw = chosen.get("effective_to")
    eff_to = date.fromisoformat(str(eff_to_raw)) if eff_to_raw else None
    raw_status = str(chosen.get("status") or "EXACT").upper()
    if raw_status == "HOLD" or chosen.get("amount_mxn") is None:
        return TariffResolution(
            schedule_id=schedule_id,
            concept_key=concept_key,
            status="HOLD_FUENTE_EN_COTEJO",
            amount_mxn=None,
            unit=str(chosen.get("unit") or "MXN"),
            as_of_date=target_date,
            effective_from=eff_from,
            effective_to=eff_to,
            fund_ref=str(chosen.get("fund_ref") or schedule_id),
            dof_pub_id=(str(chosen["dof_pub_id"]) if chosen.get("dof_pub_id") else None),
            note=str(chosen.get("note") or "Cuota en HOLD de cotejo documental; preferimos no contestar a contestar mal."),
        )

    return TariffResolution(
        schedule_id=schedule_id,
        concept_key=concept_key,
        status="EXACT",
        amount_mxn=Decimal(str(chosen["amount_mxn"])),
        unit=str(chosen.get("unit") or "MXN"),
        as_of_date=target_date,
        effective_from=eff_from,
        effective_to=eff_to,
        fund_ref=str(chosen.get("fund_ref") or schedule_id),
        dof_pub_id=(str(chosen["dof_pub_id"]) if chosen.get("dof_pub_id") else None),
        note=str(chosen.get("note") or ""),
    )


def builtin_verified_parameter_snapshot() -> dict[str, Any]:
    """Corte minimo con la UMA 2026 verificada (DOF 09-01-2026) para evaluacion sin red."""
    series = {
        "UMA_DIARIA": [
            {
                "value": "117.31",
                "unit": "MXN",
                "effective_from": "2026-02-01",
                "effective_to": "2027-02-01",
                "published_at": "2026-01-09",
                "dof_pub_id": "gJ2kbEkqt5vBvmBiebg",
                "source_sha256": hashlib.sha256(b"UMA_2026:117.31:gJ2kbEkqt5vBvmBiebg").hexdigest(),
            }
        ]
    }
    tariffs: dict[str, Any] = {}
    payload: dict[str, Any] = {
        "schema_version": PARAMETER_SCHEMA_VERSION,
        "version": "2026.12.01-builtin",
        "generated_at_cdmx": "2026-12-01T07:00:00-06:00",
        "series": series,
        "tariffs": tariffs,
    }
    payload["sha384"] = canonical_parameter_payload_hash(payload)
    return payload
