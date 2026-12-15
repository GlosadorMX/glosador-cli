"""Pruebas de parametros bitemporales, cuotas LFD HOLD, obligaciones y deriva normativa."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from lex_core.crypto_seal import (
    build_compliance_certificate,
    certify_operational_key,
    generate_operational_keypair,
    generate_root_keypair,
    sign_blind_digest_sha384,
)
from lex_core.obligations import OBLIGATION_REGISTRY, evaluate_obligation
from lex_core.parameters import (
    PARAMETER_SCHEMA_VERSION,
    ParameterNotAvailableError,
    StaleSnapshotError,
    builtin_verified_parameter_snapshot,
    canonical_parameter_payload_hash,
    resolve_param,
    resolve_tariff,
    validate_parameter_snapshot,
)


def _sample_param_snapshot(*, generated_at_cdmx: str = "2026-12-14T12:10:00-06:00", signed: bool = False) -> tuple[dict, dict | None]:
    series = {
        "UMA_DIARIA": [
            {
                "value": "108.57",
                "unit": "MXN",
                "effective_from": "2024-02-01",
                "effective_to": "2025-02-01",
                "published_at": "2024-01-10",
                "dof_pub_id": "dof_uma_2024",
                "source_sha256": "a" * 64,
            },
            {
                "value": "117.31",
                "unit": "MXN",
                "effective_from": "2026-02-01",
                "effective_to": "2027-02-01",
                "published_at": "2026-01-09",
                "dof_pub_id": "gJ2kbEkqt5vBvmBiebg",
                "source_sha256": "b" * 64,
            },
        ],
        "UDI": [
            {
                "value": "8.321456",
                "unit": "MXN",
                "effective_from": "2026-12-14",
                "effective_to": "2026-12-15",
                "published_at": "2026-12-10",
                "dof_pub_id": "dof_udi_20261214",
                "source_sha256": "c" * 64,
            }
        ],
    }
    tariffs = {
        "lfd": [
            {
                "concept_key": "lfd:52",
                "status": "EXACT",
                "amount_mxn": "4512.75",
                "unit": "MXN",
                "effective_from": "2026-01-01",
                "effective_to": "2027-01-01",
                "fund_ref": "lfd:52",
                "dof_pub_id": "dof_lfd_2026",
            },
            {
                "concept_key": "lfd:hold_item",
                "status": "HOLD",
                "amount_mxn": None,
                "unit": "MXN",
                "effective_from": "2026-01-01",
                "effective_to": "2027-01-01",
                "fund_ref": "lfd:194-D",
            },
        ]
    }
    snap: dict = {
        "schema_version": PARAMETER_SCHEMA_VERSION,
        "version": "2026.12.14",
        "generated_at_cdmx": generated_at_cdmx,
        "series": series,
        "tariffs": tariffs,
    }
    sha384_hex = canonical_parameter_payload_hash(snap)
    snap["sha384"] = sha384_hex

    roots = None
    if signed:
        r_priv, r_pub = generate_root_keypair("glosador-root-2026-pqc")
        op_priv, op_pub = generate_operational_keypair("glosador-op-2026-q4")
        kcert = certify_operational_key(
            r_priv,
            op_pub,
            not_before_cdmx="2026-12-01T00:00:00-06:00",
            not_after_cdmx="2027-12-31T23:59:59-06:00",
        )
        snap["seal"] = sign_blind_digest_sha384(
            sha384_hex,
            op_priv=op_priv,
            key_cert=kcert,
            issued_at_cdmx=generated_at_cdmx,
        )
        roots = {r_pub["kid"]: r_pub}
    return snap, roots


def test_bitemporal_parameter_resolution_ttl_and_pqc_verification() -> None:
    snap, roots = _sample_param_snapshot(signed=True)
    cdmx_tz = timezone(timedelta(hours=-6))

    validated = validate_parameter_snapshot(
        snap,
        trusted_roots=roots,
        max_age_hours=24,
        now_cdmx=datetime(2026, 12, 14, 18, 0, tzinfo=cdmx_tz),
    )
    assert validated["version"] == "2026.12.14"

    # Historico vs 2026 con Decimal exacto (tempus regit actum)
    uma_2024 = resolve_param(snap, "UMA_DIARIA", date(2024, 5, 10))
    assert uma_2024.value == Decimal("108.57")
    uma_2026 = resolve_param(snap, "UMA_DIARIA", date(2026, 12, 14))
    assert uma_2026.value == Decimal("117.31")
    udi = resolve_param(snap, "UDI", "2026-12-14")
    assert udi.value == Decimal("8.321456")

    with pytest.raises(ParameterNotAvailableError):
        resolve_param(snap, "UDI", date(2026, 12, 20))

    # TTL fail-closed cuando el corte esta vencido
    with pytest.raises(StaleSnapshotError):
        validate_parameter_snapshot(
            snap,
            max_age_hours=12,
            now_cdmx=datetime(2026, 12, 15, 10, 0, tzinfo=cdmx_tz),
        )


def test_lfd_tariff_exact_vs_hold_and_obligations_with_norm_drift() -> None:
    snap, _ = _sample_param_snapshot(signed=False)

    exact = resolve_tariff(snap, "lfd", "lfd:52", date(2026, 12, 14))
    assert exact.status == "EXACT" and exact.amount_mxn == Decimal("4512.75")

    hold = resolve_tariff(snap, "lfd", "lfd:hold_item", date(2026, 12, 14))
    assert hold.status == "HOLD_FUENTE_EN_COTEJO" and hold.amount_mxn is None

    # Evaluacion determinista de las 5 obligaciones registradas
    v_aviso = evaluate_obligation(
        "mx.pld.inmuebles.aviso_uif",
        {"monto_mxn": "950000.00"},
        snap,
        date(2026, 12, 14),
    )
    assert v_aviso.applies is True
    assert v_aviso.status == "DUE"
    assert v_aviso.threshold_mxn == Decimal("941412.75")
    assert v_aviso.due_date == date(2027, 1, 18)  # 17 ene 2027 es domingo -> lunes 18 ene

    v_lfd = evaluate_obligation(
        "mx.lfd.cuota_vigente",
        {"schedule_id": "lfd", "concept_key": "lfd:52", "cantidad": 2, "reduccion_pct": 50},
        snap,
        date(2026, 12, 14),
    )
    assert v_lfd.status == "DUE" and v_lfd.amount_due_mxn == Decimal("4512.75")

    v_lfd_hold = evaluate_obligation(
        "mx.lfd.cuota_vigente",
        {"schedule_id": "lfd", "concept_key": "lfd:hold_item"},
        snap,
        date(2026, 12, 14),
    )
    assert v_lfd_hold.status == "HOLD_FUENTE_EN_COTEJO" and v_lfd_hold.amount_due_mxn is None

    v_eff = evaluate_obligation(
        "mx.pld.inmuebles.efectivo_tope",
        {"medio_pago": "efectivo", "monto_mxn": "950000.00"},
        snap,
        date(2026, 12, 14),
    )
    assert v_eff.status == "FORBIDDEN"

    # Si existe deriva normativa vigente en NormPin de LFPIORPI Art. 32 -> HOLD_NORM_DRIFT fail-closed
    v_drift = evaluate_obligation(
        "mx.pld.inmuebles.aviso_uif",
        {"monto_mxn": "950000.00"},
        snap,
        date(2026, 12, 14),
        active_drifts=[
            {
                "doc_id": "lfpiorpi",
                "record_num": "32",
                "expected_sha256": "lfpiorpi:32@2025-07-16",
                "actual_sha256": "nuevo_sha_reforma_2026",
                "effective_date": "2026-12-10",
                "dof_pub_id": "dof_ref_32",
            }
        ],
    )
    assert v_drift.status == "HOLD_NORM_DRIFT"
    assert len(v_drift.drift_details) == 1
    assert set(OBLIGATION_REGISTRY) >= {
        "mx.pld.inmuebles.aviso_uif",
        "mx.pld.inmuebles.efectivo_tope",
        "mx.cff.opinion_32d",
        "mx.lisr.efectivo.deducibilidad",
        "mx.lfd.cuota_vigente",
    }
    assert builtin_verified_parameter_snapshot()["series"]["UMA_DIARIA"][0]["value"] == "117.31"


def test_cli_sync_params_and_schema(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "glosador_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    snap, _ = _sample_param_snapshot(signed=False)
    src = tmp_path / "params.json"
    raw = json.dumps(snap).encode("utf-8")
    src.write_bytes(raw)
    sha384_hex = hashlib.sha384(raw).hexdigest()

    runner = CliRunner()
    res = runner.invoke(app, ["sync", "params", "--source", str(src), "--sha384", sha384_hex])
    assert res.exit_code == 0, res.stdout
    data = json.loads(res.stdout)
    assert data["ok"] is True
    assert data["series_count"] == 2
    assert data["sha384"] == sha384_hex

    sch = runner.invoke(app, ["schema", "sync", "params"])
    assert sch.exit_code == 0
    assert json.loads(sch.stdout)["cmd"] == "sync params"
