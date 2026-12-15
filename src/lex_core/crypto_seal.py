"""Sello criptografico hibrido post-cuantico (Ed25519 + ML-DSA-65 FIPS 204) y Arbol de Merkle SHA-384 (CNSA 2.0)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, Mapping, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

CERT_SCHEMA_VERSION = "glosador.compliance_certificate.v1"
KEYCERT_SCHEMA_VERSION = "glosador.key_certificate.v1"
ALG_ROOT_HYBRID = "HYBRID-ED25519-MLDSA87-SHA512"
ALG_OP_HYBRID = "HYBRID-ED25519-MLDSA65-SHA384"

_DOMAIN_KEYCERT = b"GLOSADOR-KEYCERT-V1\x00"
_DOMAIN_CERT = b"GLOSADOR-CERT-V1\x00"
_DOMAIN_STH = b"GLOSADOR-MERKLE-STH-V1\x00"
_DOMAIN_SUBJECT = b"GLOSADOR-SUBJECT-V1\x00"
_HEX96_RE = re.compile(r"^[0-9a-f]{96}$")


class SealVerificationError(ValueError):
    """Fallo criptografico o estructural al verificar un sello post-cuantico."""


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise SealVerificationError("Campo base64url vacio o invalido.")
    pad = "=" * ((4 - (len(text) % 4)) % 4)
    try:
        return base64.urlsafe_b64decode((text + pad).encode("ascii"))
    except Exception as exc:
        raise SealVerificationError("Codificacion base64url corrupta.") from exc


def canonical_jcs_bytes(payload: Any) -> bytes:
    """Serializacion JSON canonica determinista (subconjunto estricto RFC 8785 JCS)."""
    try:
        rendered = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Objeto no canonizable en JCS: {exc}") from exc
    return rendered.encode("utf-8")


def sha384_hex(data: bytes) -> str:
    return hashlib.sha384(data).hexdigest()


def sha512_hex(data: bytes) -> str:
    return hashlib.sha512(data).hexdigest()


def _assert_hex96(value: str, label: str = "digest") -> str:
    clean = str(value or "").strip().lower()
    if not _HEX96_RE.fullmatch(clean):
        raise SealVerificationError(f"{label} requiere SHA-384 hex exacto de 96 caracteres.")
    return clean


def _parse_cdmx_dt(ts: str, field: str) -> datetime:
    if not isinstance(ts, str) or not ts or ts.endswith("Z") or ts.endswith("+00:00"):
        raise SealVerificationError(f"{field} debe estar en horario CDMX (-06:00).")
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError as exc:
        raise SealVerificationError(f"{field} con formato ISO invalido.") from exc
    if dt.utcoffset() != timedelta(hours=-6):
        raise SealVerificationError(f"{field} requiere desplazamiento exacto -06:00.")
    return dt


# ── Arbol de Merkle SHA-384 con separacion de dominios (RFC 6962 §2.1) ──────


def merkle_leaf_hash_sha384(payload_digest_bytes: bytes) -> str:
    """Hash de hoja: SHA-384(0x00 || payload_digest_bytes)."""
    return hashlib.sha384(b"\x00" + payload_digest_bytes).hexdigest()


def merkle_node_hash_sha384(left_hex: str, right_hex: str) -> str:
    """Hash de nodo interno: SHA-384(0x01 || left || right)."""
    left = bytes.fromhex(_assert_hex96(left_hex, "left_node"))
    right = bytes.fromhex(_assert_hex96(right_hex, "right_node"))
    return hashlib.sha384(b"\x01" + left + right).hexdigest()


def build_merkle_tree_sha384(leaf_hashes: Sequence[str], target_index: int) -> tuple[str, list[dict[str, str]]]:
    """Construye raiz SHA-384 y prueba de inclusion O(log N) para target_index."""
    if not leaf_hashes:
        raise ValueError("El arbol de Merkle requiere al menos una hoja.")
    if not (0 <= target_index < len(leaf_hashes)):
        raise ValueError("target_index fuera de rango.")

    level = [_assert_hex96(h, "leaf") for h in leaf_hashes]
    idx = target_index
    proof: list[dict[str, str]] = []

    while len(level) > 1:
        next_level: list[str] = []
        for pos in range(0, len(level), 2):
            if pos + 1 < len(level):
                left, right = level[pos], level[pos + 1]
                parent = merkle_node_hash_sha384(left, right)
                if idx == pos:
                    proof.append({"side": "R", "hash": right})
                    idx = len(next_level)
                elif idx == pos + 1:
                    proof.append({"side": "L", "hash": left})
                    idx = len(next_level)
                next_level.append(parent)
            else:
                # Nodo impar promovido sin duplicacion vulnerable (estilo RFC 6962).
                if idx == pos:
                    idx = len(next_level)
                next_level.append(level[pos])
        level = next_level

    return level[0], proof


def verify_merkle_inclusion_sha384(
    leaf_hash_hex: str,
    expected_root_hex: str,
    proof: Sequence[Mapping[str, str]],
) -> bool:
    """Verifica en tiempo constante una prueba de inclusion Merkle SHA-384."""
    current = _assert_hex96(leaf_hash_hex, "leaf_hash")
    root = _assert_hex96(expected_root_hex, "expected_root")
    for step in proof:
        if not isinstance(step, Mapping):
            raise SealVerificationError("Paso de prueba Merkle invalido.")
        side = str(step.get("side") or "")
        sibling = _assert_hex96(str(step.get("hash") or ""), "sibling_hash")
        if side == "L":
            current = merkle_node_hash_sha384(sibling, current)
        elif side == "R":
            current = merkle_node_hash_sha384(current, sibling)
        else:
            raise SealVerificationError(f"Direccion de prueba Merkle invalida: {side!r}")
    return hmac.compare_digest(current, root)


# ── Jerarquia de llaves hibridas (Raiz ML-DSA-87 y Operativa ML-DSA-65) ─────


def _raw_pub(key: Any) -> str:
    return _b64u_encode(
        key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    )


def _raw_priv(key: Any) -> str:
    return _b64u_encode(
        key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )


def generate_root_keypair(kid: str) -> tuple[dict[str, str], dict[str, str]]:
    """Genera llave raiz hibrida Ed25519 + ML-DSA-87 (FIPS 204 Nivel 5)."""
    ed_sk = ed25519.Ed25519PrivateKey.generate()
    pq_sk = mldsa.MLDSA87PrivateKey.generate()
    priv = {
        "kid": kid,
        "alg": ALG_ROOT_HYBRID,
        "ed25519_priv": _raw_priv(ed_sk),
        "mldsa87_priv": _raw_priv(pq_sk),
    }
    pub = {
        "kid": kid,
        "alg": ALG_ROOT_HYBRID,
        "ed25519_pub": _raw_pub(ed_sk.public_key()),
        "mldsa87_pub": _raw_pub(pq_sk.public_key()),
    }
    return priv, pub


def generate_operational_keypair(kid: str) -> tuple[dict[str, str], dict[str, str]]:
    """Genera llave operativa hibrida Ed25519 + ML-DSA-65 (FIPS 204 Nivel 3)."""
    ed_sk = ed25519.Ed25519PrivateKey.generate()
    pq_sk = mldsa.MLDSA65PrivateKey.generate()
    priv = {
        "kid": kid,
        "alg": ALG_OP_HYBRID,
        "ed25519_priv": _raw_priv(ed_sk),
        "mldsa65_priv": _raw_priv(pq_sk),
    }
    pub = {
        "kid": kid,
        "alg": ALG_OP_HYBRID,
        "ed25519_pub": _raw_pub(ed_sk.public_key()),
        "mldsa65_pub": _raw_pub(pq_sk.public_key()),
    }
    return priv, pub


def parse_trusted_roots_payload(payload: Any) -> dict[str, dict[str, str]]:
    """Normaliza un archivo de llaves raiz confiables (/.well-known/glosador-keys.json, mapa o llave unica)."""
    if not isinstance(payload, Mapping):
        raise SealVerificationError("El catalogo de llaves raiz debe ser un objeto JSON.")
    candidates: list[Mapping[str, Any]] = []
    if isinstance(payload.get("roots"), list):
        candidates = [item for item in payload["roots"] if isinstance(item, Mapping)]
    elif payload.get("alg") == ALG_ROOT_HYBRID and isinstance(payload.get("kid"), str):
        candidates = [payload]
    else:
        for key, val in payload.items():
            if isinstance(val, Mapping) and val.get("alg") == ALG_ROOT_HYBRID:
                entry = dict(val)
                entry.setdefault("kid", str(key))
                candidates.append(entry)
    pub_map: dict[str, dict[str, str]] = {}
    for item in candidates:
        kid = str(item.get("kid") or "").strip()
        ed_pub = str(item.get("ed25519_pub") or "").strip()
        pq_pub = str(item.get("mldsa87_pub") or "").strip()
        if not kid or item.get("alg") != ALG_ROOT_HYBRID or not ed_pub or not pq_pub:
            raise SealVerificationError("Entrada de llave raiz invalida o incompleta.")
        pub_map[kid] = {
            "kid": kid,
            "alg": ALG_ROOT_HYBRID,
            "ed25519_pub": ed_pub,
            "mldsa87_pub": pq_pub,
        }
    if not pub_map:
        raise SealVerificationError("No se encontro ninguna llave raiz HYBRID-ED25519-MLDSA87-SHA512.")
    return pub_map


def certify_operational_key(
    root_priv: Mapping[str, str],
    op_pub: Mapping[str, str],
    *,
    not_before_cdmx: str,
    not_after_cdmx: str,
    purpose: str = "compliance_seal",
) -> dict[str, Any]:
    """Emite certificado de llave operativa firmado con Ed25519 + ML-DSA-87 sobre SHA-512."""
    t0 = _parse_cdmx_dt(not_before_cdmx, "not_before_cdmx")
    t1 = _parse_cdmx_dt(not_after_cdmx, "not_after_cdmx")
    if t1 <= t0:
        raise ValueError("not_after_cdmx debe ser posterior a not_before_cdmx.")
    if op_pub.get("alg") != ALG_OP_HYBRID:
        raise ValueError("Llave operativa requiere ALG_OP_HYBRID.")

    descriptor = {
        "schema_version": KEYCERT_SCHEMA_VERSION,
        "root_kid": str(root_priv["kid"]),
        "kid": str(op_pub["kid"]),
        "alg": ALG_OP_HYBRID,
        "purpose": purpose,
        "not_before_cdmx": not_before_cdmx,
        "not_after_cdmx": not_after_cdmx,
        "ed25519_pub": str(op_pub["ed25519_pub"]),
        "mldsa65_pub": str(op_pub["mldsa65_pub"]),
    }
    digest = hashlib.sha512(_DOMAIN_KEYCERT + canonical_jcs_bytes(descriptor)).digest()
    ed_sk = ed25519.Ed25519PrivateKey.from_private_bytes(_b64u_decode(root_priv["ed25519_priv"]))
    pq_sk = mldsa.MLDSA87PrivateKey.from_seed_bytes(_b64u_decode(root_priv["mldsa87_priv"]))
    return {
        "descriptor": descriptor,
        "root_alg": ALG_ROOT_HYBRID,
        "ed25519_sig": _b64u_encode(ed_sk.sign(digest)),
        "mldsa87_sig": _b64u_encode(pq_sk.sign(digest)),
    }


def verify_operational_key_cert(
    key_cert: Mapping[str, Any],
    trusted_roots: Mapping[str, Mapping[str, str]],
    *,
    at_cdmx: str | None = None,
) -> dict[str, Any]:
    """Verifica cadena Raiz (ML-DSA-87 + Ed25519) -> Llave Operativa y ventana de validez."""
    desc = key_cert.get("descriptor")
    if not isinstance(desc, Mapping) or desc.get("schema_version") != KEYCERT_SCHEMA_VERSION:
        raise SealVerificationError("key_cert invalido o version no soportada.")
    if key_cert.get("root_alg") != ALG_ROOT_HYBRID or desc.get("alg") != ALG_OP_HYBRID:
        raise SealVerificationError("Algoritmo de key_cert no admitido.")

    root_kid = str(desc.get("root_kid") or "")
    root_pub = trusted_roots.get(root_kid)
    if not isinstance(root_pub, Mapping) or root_pub.get("alg") != ALG_ROOT_HYBRID:
        raise SealVerificationError(f"Llave raiz no confiable o desconocida: {root_kid!r}")

    t_before = _parse_cdmx_dt(str(desc.get("not_before_cdmx") or ""), "not_before_cdmx")
    t_after = _parse_cdmx_dt(str(desc.get("not_after_cdmx") or ""), "not_after_cdmx")
    if at_cdmx is not None:
        t_eval = _parse_cdmx_dt(at_cdmx, "issued_at_cdmx")
        if not (t_before <= t_eval <= t_after):
            raise SealVerificationError("Certificado emitido fuera de la vigencia de la llave operativa.")

    digest = hashlib.sha512(_DOMAIN_KEYCERT + canonical_jcs_bytes(dict(desc))).digest()
    try:
        ed_pk = ed25519.Ed25519PublicKey.from_public_bytes(_b64u_decode(str(root_pub["ed25519_pub"])))
        pq_pk = mldsa.MLDSA87PublicKey.from_public_bytes(_b64u_decode(str(root_pub["mldsa87_pub"])))
        ed_pk.verify(_b64u_decode(str(key_cert.get("ed25519_sig") or "")), digest)
        pq_pk.verify(_b64u_decode(str(key_cert.get("mldsa87_sig") or "")), digest)
    except InvalidSignature as exc:
        raise SealVerificationError("Firma raiz hibrida invalida sobre key_cert.") from exc
    return dict(desc)


# ── Compromiso Salado SHA-384 y Sellado / Verificacion de Certificados ──────


def salted_subject_commitment_sha384(
    *,
    rfc: str = "",
    nombre: str = "",
    salt_hex: str | None = None,
) -> tuple[str, str]:
    """Compromiso criptografico SHA-384(dominio || salt_48B || rfc_norm || 0x00 || nombre_norm)."""
    clean_rfc = re.sub(r"[^A-Z0-9]", "", str(rfc or "").upper().strip())
    clean_name = " ".join(str(nombre or "").split()).strip().casefold()
    if not clean_rfc and not clean_name:
        raise ValueError("Se requiere rfc o nombre para construir subject_commitment.")
    salt = _assert_hex96(salt_hex, "salt_hex") if salt_hex is not None else secrets.token_hex(48)
    preimage = (
        _DOMAIN_SUBJECT
        + bytes.fromhex(salt)
        + clean_rfc.encode("utf-8")
        + b"\x00"
        + clean_name.encode("utf-8")
    )
    return hashlib.sha384(preimage).hexdigest(), salt


def _sign_op_digest(digest384: bytes, op_priv: Mapping[str, str]) -> tuple[str, str]:
    ed_sk = ed25519.Ed25519PrivateKey.from_private_bytes(_b64u_decode(op_priv["ed25519_priv"]))
    pq_sk = mldsa.MLDSA65PrivateKey.from_seed_bytes(_b64u_decode(op_priv["mldsa65_priv"]))
    return _b64u_encode(ed_sk.sign(digest384)), _b64u_encode(pq_sk.sign(digest384))


def _verify_op_digest(digest384: bytes, ed_sig: str, pq_sig: str, op_desc: Mapping[str, Any]) -> None:
    try:
        ed_pk = ed25519.Ed25519PublicKey.from_public_bytes(_b64u_decode(str(op_desc["ed25519_pub"])))
        pq_pk = mldsa.MLDSA65PublicKey.from_public_bytes(_b64u_decode(str(op_desc["mldsa65_pub"])))
        ed_pk.verify(_b64u_decode(ed_sig), digest384)
        pq_pk.verify(_b64u_decode(pq_sig), digest384)
    except InvalidSignature as exc:
        raise SealVerificationError("Firma operativa hibrida (Ed25519 + ML-DSA-65) invalida.") from exc


def sign_blind_digest_sha384(
    body_sha384_hex: str,
    *,
    op_priv: Mapping[str, str],
    key_cert: Mapping[str, Any],
    all_leaf_hashes: Sequence[str] | None = None,
    leaf_index: int = 0,
    issued_at_cdmx: str,
) -> dict[str, Any]:
    """Notario Ciego: firma unicamente un digest SHA-384 de 48 bytes (0 PII) y anexa prueba Merkle."""
    clean_hex = _assert_hex96(body_sha384_hex, "body_sha384")
    _parse_cdmx_dt(issued_at_cdmx, "issued_at_cdmx")
    digest_bytes = bytes.fromhex(clean_hex)
    ed_sig, pq_sig = _sign_op_digest(digest_bytes, op_priv)

    leaf_hex = merkle_leaf_hash_sha384(digest_bytes)
    leaves = list(all_leaf_hashes) if all_leaf_hashes is not None else [leaf_hex]
    root_hex, proof = build_merkle_tree_sha384(leaves, leaf_index)
    sth_payload = {
        "tree_size": len(leaves),
        "root_sha384": root_hex,
        "issued_at_cdmx": issued_at_cdmx,
        "kid": str(op_priv["kid"]),
    }
    sth_digest = hashlib.sha384(_DOMAIN_STH + canonical_jcs_bytes(sth_payload)).digest()
    sth_ed, sth_pq = _sign_op_digest(sth_digest, op_priv)

    return {
        "alg": ALG_OP_HYBRID,
        "kid": str(op_priv["kid"]),
        "body_sha384": clean_hex,
        "ed25519_sig": ed_sig,
        "mldsa65_sig": pq_sig,
        "key_cert": dict(key_cert),
        "transparency_log": {
            "leaf_index": leaf_index,
            "leaf_sha384": leaf_hex,
            "inclusion_proof": proof,
            "signed_tree_head": {
                **sth_payload,
                "ed25519_sig": sth_ed,
                "mldsa65_sig": sth_pq,
            },
        },
    }


def build_compliance_certificate(
    *,
    cert_id: str,
    issued_at_cdmx: str,
    as_of_date: str,
    subject_commitment_sha384: str,
    provenance_pins: Mapping[str, Any],
    verdict: Mapping[str, Any],
    op_priv: Mapping[str, str],
    key_cert: Mapping[str, Any],
    all_leaf_hashes: Sequence[str] | None = None,
    leaf_index: int = 0,
    private_disclosure: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construye certificado completo autocontenido glosador.compliance_certificate.v1."""
    _parse_cdmx_dt(issued_at_cdmx, "issued_at_cdmx")
    commitment = _assert_hex96(subject_commitment_sha384, "subject_commitment_sha384")
    body = {
        "schema_version": CERT_SCHEMA_VERSION,
        "cert_id": str(cert_id),
        "issuer": "https://glosador.com.mx",
        "issued_at_cdmx": issued_at_cdmx,
        "as_of_date": str(as_of_date),
        "subject_commitment_sha384": commitment,
        "provenance_pins": dict(provenance_pins),
        "verdict": dict(verdict),
    }
    body_sha384 = hashlib.sha384(_DOMAIN_CERT + canonical_jcs_bytes(body)).hexdigest()
    seal = sign_blind_digest_sha384(
        body_sha384,
        op_priv=op_priv,
        key_cert=key_cert,
        all_leaf_hashes=all_leaf_hashes,
        leaf_index=leaf_index,
        issued_at_cdmx=issued_at_cdmx,
    )
    cert: dict[str, Any] = {"body": body, "seal": seal}
    if private_disclosure is not None:
        cert["private_disclosure"] = dict(private_disclosure)
    return cert


def verify_compliance_certificate(
    certificate: Mapping[str, Any],
    *,
    trusted_roots: Mapping[str, Mapping[str, str]],
) -> dict[str, Any]:
    """Verifica 100% offline cadena PQC, firmas Ed25519+ML-DSA-65, Merkle SHA-384 y disclosure."""
    if not isinstance(certificate, Mapping):
        raise SealVerificationError("El certificado debe ser un objeto JSON.")
    body = certificate.get("body")
    seal = certificate.get("seal")
    if not isinstance(body, Mapping) or not isinstance(seal, Mapping):
        raise SealVerificationError("Faltan bloques 'body' o 'seal' en el certificado.")
    if body.get("schema_version") != CERT_SCHEMA_VERSION:
        raise SealVerificationError(f"schema_version no soportada: {body.get('schema_version')!r}")
    if seal.get("alg") != ALG_OP_HYBRID:
        raise SealVerificationError(f"Algoritmo de sello no admitido: {seal.get('alg')!r}")

    issued_at = str(body.get("issued_at_cdmx") or "")
    key_cert = seal.get("key_cert")
    if not isinstance(key_cert, Mapping):
        raise SealVerificationError("Falta 'key_cert' incrustado en el sello.")
    op_desc = verify_operational_key_cert(key_cert, trusted_roots, at_cdmx=issued_at)
    if str(seal.get("kid") or "") != op_desc["kid"]:
        raise SealVerificationError("Desajuste de 'kid' entre sello y key_cert.")

    expected_body_sha = hashlib.sha384(_DOMAIN_CERT + canonical_jcs_bytes(dict(body))).hexdigest()
    declared_body_sha = _assert_hex96(str(seal.get("body_sha384") or ""), "seal.body_sha384")
    if not hmac.compare_digest(expected_body_sha, declared_body_sha):
        raise SealVerificationError("El cuerpo del certificado fue alterado (SHA-384 no coincide).")

    body_digest_bytes = bytes.fromhex(expected_body_sha)
    _verify_op_digest(
        body_digest_bytes,
        str(seal.get("ed25519_sig") or ""),
        str(seal.get("mldsa65_sig") or ""),
        op_desc,
    )

    tlog = seal.get("transparency_log")
    merkle_verified = False
    if tlog is not None:
        if not isinstance(tlog, Mapping):
            raise SealVerificationError("transparency_log malformado.")
        expected_leaf = merkle_leaf_hash_sha384(body_digest_bytes)
        declared_leaf = _assert_hex96(str(tlog.get("leaf_sha384") or ""), "leaf_sha384")
        if not hmac.compare_digest(expected_leaf, declared_leaf):
            raise SealVerificationError("leaf_sha384 no corresponde al cuerpo del certificado.")
        sth = tlog.get("signed_tree_head")
        if not isinstance(sth, Mapping):
            raise SealVerificationError("Falta signed_tree_head en transparency_log.")
        sth_payload = {
            "tree_size": int(sth.get("tree_size") or 0),
            "root_sha384": _assert_hex96(str(sth.get("root_sha384") or ""), "root_sha384"),
            "issued_at_cdmx": str(sth.get("issued_at_cdmx") or ""),
            "kid": str(sth.get("kid") or ""),
        }
        _parse_cdmx_dt(sth_payload["issued_at_cdmx"], "sth.issued_at_cdmx")
        if sth_payload["kid"] != op_desc["kid"]:
            raise SealVerificationError("kid de signed_tree_head no coincide con key_cert.")
        sth_digest = hashlib.sha384(_DOMAIN_STH + canonical_jcs_bytes(sth_payload)).digest()
        _verify_op_digest(
            sth_digest,
            str(sth.get("ed25519_sig") or ""),
            str(sth.get("mldsa65_sig") or ""),
            op_desc,
        )
        proof = tlog.get("inclusion_proof")
        if not isinstance(proof, list) or not verify_merkle_inclusion_sha384(
            expected_leaf, sth_payload["root_sha384"], proof
        ):
            raise SealVerificationError("Prueba de inclusion en Arbol de Merkle SHA-384 invalida.")
        merkle_verified = True

    disclosure = certificate.get("private_disclosure")
    disclosure_verified: bool | None = None
    if disclosure is not None:
        if not isinstance(disclosure, Mapping):
            raise SealVerificationError("private_disclosure malformado.")
        recomputed, _ = salted_subject_commitment_sha384(
            rfc=str(disclosure.get("rfc") or ""),
            nombre=str(disclosure.get("nombre") or ""),
            salt_hex=str(disclosure.get("salt") or ""),
        )
        target_commit = _assert_hex96(
            str(body.get("subject_commitment_sha384") or ""), "subject_commitment_sha384"
        )
        if not hmac.compare_digest(recomputed, target_commit):
            raise SealVerificationError("private_disclosure no coincide con subject_commitment_sha384.")
        disclosure_verified = True

    return {
        "ok": True,
        "cert_id": str(body.get("cert_id") or ""),
        "alg": ALG_OP_HYBRID,
        "root_kid": op_desc["root_kid"],
        "operational_kid": op_desc["kid"],
        "issued_at_cdmx": issued_at,
        "as_of_date": str(body.get("as_of_date") or ""),
        "body_sha384": expected_body_sha,
        "ed25519_valid": True,
        "mldsa65_fips204_valid": True,
        "merkle_sha384_valid": merkle_verified,
        "private_disclosure_valid": disclosure_verified,
    }
