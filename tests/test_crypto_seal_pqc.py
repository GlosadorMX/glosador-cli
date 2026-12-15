"""Pruebas del sello hibrido post-cuantico (Ed25519 + ML-DSA-65 FIPS 204) y Arbol de Merkle SHA-384."""

from __future__ import annotations

import copy
import hashlib
import json
import socket
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from lex_core.crypto_seal import (
    ALG_OP_HYBRID,
    ALG_ROOT_HYBRID,
    SealVerificationError,
    _b64u_decode,
    _b64u_encode,
    build_compliance_certificate,
    canonical_jcs_bytes,
    certify_operational_key,
    generate_operational_keypair,
    generate_root_keypair,
    merkle_leaf_hash_sha384,
    merkle_node_hash_sha384,
    parse_trusted_roots_payload,
    salted_subject_commitment_sha384,
    verify_compliance_certificate,
)


def _flip_first_byte_b64u(b64_text: str) -> str:
    raw = bytearray(_b64u_decode(b64_text))
    raw[0] ^= 0xFF
    return _b64u_encode(bytes(raw))


@pytest.fixture(scope="module")
def pqc_fixture_chain() -> dict:
    root_priv, root_pub = generate_root_keypair("glosador-root-2026-pqc")
    op_priv, op_pub = generate_operational_keypair("glosador-op-2026-q4")
    key_cert = certify_operational_key(
        root_priv,
        op_pub,
        not_before_cdmx="2026-12-01T00:00:00-06:00",
        not_after_cdmx="2027-12-01T00:00:00-06:00",
    )
    commitment, salt = salted_subject_commitment_sha384(
        rfc="XAXX010101000",
        nombre="Desarrollos Aluna Xperience S.A.P.I. de C.V.",
    )
    provenance_pins = {
        "rulepack": {"domain": "inmobiliario-mx", "version": "2026.12.01"},
        "watchlist_snapshot_sha384": hashlib.sha384(b"watchlist-2026-12-14").hexdigest(),
        "parameter_snapshot_sha384": hashlib.sha384(b"params-2026-12-14").hexdigest(),
    }
    verdict = {"status": "ALLOWED", "sev": "INFO", "codes": []}

    # Precalcular hoja real en indice 3 dentro de un arbol impar de 5 hojas.
    body_preview = {
        "schema_version": "glosador.compliance_certificate.v1",
        "cert_id": "cert_20261214_0001",
        "issuer": "https://glosador.com.mx",
        "issued_at_cdmx": "2026-12-14T18:30:00-06:00",
        "as_of_date": "2026-12-14",
        "subject_commitment_sha384": commitment,
        "provenance_pins": provenance_pins,
        "verdict": verdict,
    }
    target_body_digest = hashlib.sha384(
        b"GLOSADOR-CERT-V1\x00" + canonical_jcs_bytes(body_preview)
    ).digest()
    target_leaf = merkle_leaf_hash_sha384(target_body_digest)
    other_leaves = [merkle_leaf_hash_sha384(f"other-{i}".encode("utf-8")) for i in range(4)]
    leaves = [other_leaves[0], other_leaves[1], other_leaves[2], target_leaf, other_leaves[3]]

    cert = build_compliance_certificate(
        cert_id="cert_20261214_0001",
        issued_at_cdmx="2026-12-14T18:30:00-06:00",
        as_of_date="2026-12-14",
        subject_commitment_sha384=commitment,
        provenance_pins=provenance_pins,
        verdict=verdict,
        op_priv=op_priv,
        key_cert=key_cert,
        all_leaf_hashes=leaves,
        leaf_index=3,
    )
    return {
        "root_priv": root_priv,
        "root_pub": root_pub,
        "op_priv": op_priv,
        "op_pub": op_pub,
        "key_cert": key_cert,
        "commitment": commitment,
        "salt": salt,
        "cert": cert,
    }


def test_pqc_root_to_operational_chain_and_merkle_sha384(pqc_fixture_chain: dict) -> None:
    root_pub = pqc_fixture_chain["root_pub"]
    cert = pqc_fixture_chain["cert"]

    assert root_pub["alg"] == ALG_ROOT_HYBRID
    assert cert["seal"]["alg"] == ALG_OP_HYBRID
    assert len(cert["seal"]["body_sha384"]) == 96
    assert len(cert["seal"]["transparency_log"]["signed_tree_head"]["root_sha384"]) == 96

    for payload in (
        {"roots": [root_pub]},
        {root_pub["kid"]: root_pub},
        root_pub,
    ):
        roots = parse_trusted_roots_payload(payload)
        res = verify_compliance_certificate(cert, trusted_roots=roots)
        assert res["ok"] is True
        assert res["ed25519_valid"] is True
        assert res["mldsa65_fips204_valid"] is True
        assert res["merkle_sha384_valid"] is True
        assert res["private_disclosure_valid"] is None


def test_hybrid_signature_requires_strict_and_both_ed25519_and_mldsa65(pqc_fixture_chain: dict) -> None:
    roots = {pqc_fixture_chain["root_pub"]["kid"]: pqc_fixture_chain["root_pub"]}

    bad_ed = copy.deepcopy(pqc_fixture_chain["cert"])
    bad_ed["seal"]["ed25519_sig"] = _flip_first_byte_b64u(bad_ed["seal"]["ed25519_sig"])
    with pytest.raises(SealVerificationError, match="Ed25519 \\+ ML-DSA-65"):
        verify_compliance_certificate(bad_ed, trusted_roots=roots)

    bad_pq = copy.deepcopy(pqc_fixture_chain["cert"])
    bad_pq["seal"]["mldsa65_sig"] = _flip_first_byte_b64u(bad_pq["seal"]["mldsa65_sig"])
    with pytest.raises(SealVerificationError, match="Ed25519 \\+ ML-DSA-65"):
        verify_compliance_certificate(bad_pq, trusted_roots=roots)

    bad_body = copy.deepcopy(pqc_fixture_chain["cert"])
    bad_body["body"]["verdict"]["status"] = "BLOCKED"
    with pytest.raises(SealVerificationError, match="SHA-384 no coincide"):
        verify_compliance_certificate(bad_body, trusted_roots=roots)

    out_of_window = copy.deepcopy(pqc_fixture_chain["cert"])
    out_of_window["body"]["issued_at_cdmx"] = "2028-05-01T12:00:00-06:00"
    with pytest.raises(SealVerificationError, match="fuera de la vigencia"):
        verify_compliance_certificate(out_of_window, trusted_roots=roots)

    utc_z = copy.deepcopy(pqc_fixture_chain["cert"])
    utc_z["body"]["issued_at_cdmx"] = "2026-12-14T18:30:00Z"
    with pytest.raises(SealVerificationError, match="-06:00"):
        verify_compliance_certificate(utc_z, trusted_roots=roots)


def test_merkle_sha384_domain_separation_prevents_second_preimage(pqc_fixture_chain: dict) -> None:
    left_hex = hashlib.sha384(b"left").hexdigest()
    right_hex = hashlib.sha384(b"right").hexdigest()
    internal_node = merkle_node_hash_sha384(left_hex, right_hex)
    spoofed_leaf = merkle_leaf_hash_sha384(bytes.fromhex(left_hex) + bytes.fromhex(right_hex))
    assert internal_node != spoofed_leaf
    assert len(internal_node) == 96

    roots = {pqc_fixture_chain["root_pub"]["kid"]: pqc_fixture_chain["root_pub"]}
    tampered_merkle = copy.deepcopy(pqc_fixture_chain["cert"])
    tampered_merkle["seal"]["transparency_log"]["inclusion_proof"][0]["hash"] = left_hex
    with pytest.raises(SealVerificationError, match="Merkle SHA-384 invalida"):
        verify_compliance_certificate(tampered_merkle, trusted_roots=roots)


def test_cli_verify_cert_offline_and_salted_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pqc_fixture_chain: dict
) -> None:
    def _deny_socket(*args, **kwargs):
        raise RuntimeError("Red bloqueada: verify-cert es 100% offline")

    monkeypatch.setattr(socket, "socket", _deny_socket)
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "empty_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delitem(sys.modules, "httpx", raising=False)

    cert_path = tmp_path / "expediente.glosador-cert.json"
    roots_path = tmp_path / "glosador-keys.json"
    cert_path.write_text(json.dumps(pqc_fixture_chain["cert"]), encoding="utf-8")
    roots_path.write_text(
        json.dumps({"roots": [pqc_fixture_chain["root_pub"]]}), encoding="utf-8"
    )

    runner = CliRunner()

    # Fail-closed sin --roots ni trusted_roots.json local -> ExitCode.UNVERIFIED_SOURCE (6)
    no_roots = runner.invoke(app, ["verify-cert", str(cert_path)])
    assert no_roots.exit_code == 6
    assert json.loads(no_roots.stdout)["code"] == "UNTRUSTED_ROOT"

    # Verificacion exitosa + apertura del compromiso salado SHA-384
    ok_res = runner.invoke(
        app,
        [
            "verify-cert",
            str(cert_path),
            "--roots",
            str(roots_path),
            "--rfc",
            "xaxx-010101-000",
            "--nombre",
            "  Desarrollos   Aluna Xperience S.A.P.I. de C.V. ",
            "--salt",
            pqc_fixture_chain["salt"],
        ],
    )
    assert ok_res.exit_code == 0, ok_res.stdout
    parsed = json.loads(ok_res.stdout)
    assert parsed["ok"] is True
    assert parsed["ed25519_valid"] is True
    assert parsed["mldsa65_fips204_valid"] is True
    assert parsed["merkle_sha384_valid"] is True
    assert parsed["private_disclosure_valid"] is True
    assert "httpx" not in sys.modules

    # RFC equivocado con el mismo salt -> ExitCode 6
    wrong_rfc = runner.invoke(
        app,
        [
            "verify-cert",
            str(cert_path),
            "--roots",
            str(roots_path),
            "--rfc",
            "GODE561231GR8",
            "--nombre",
            "Desarrollos Aluna Xperience S.A.P.I. de C.V.",
            "--salt",
            pqc_fixture_chain["salt"],
        ],
    )
    assert wrong_rfc.exit_code == 6
    assert json.loads(wrong_rfc.stdout)["code"] == "SEAL_VERIFICATION_FAILED"
