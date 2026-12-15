"""Contrato local del corte glosador.watchlist_snapshot.v1."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile


class SnapshotIntegrityError(ValueError):
    """Fallo de integridad criptografica o estructural del snapshot."""


def validate_snapshot(snapshot: dict) -> None:
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("schema_version") != "glosador.watchlist_snapshot.v1"
    ):
        raise ValueError("Se requiere glosador.watchlist_snapshot.v1")
    version = snapshot.get("version")
    if (
        not isinstance(version, str)
        or not version.strip()
        or "demo" in version.lower()
        or snapshot.get("synthetic_fixture")
    ):
        raise ValueError("Se requiere una version de produccion (no demo)")
    try:
        generated = datetime.fromisoformat(snapshot["generated_at_cdmx"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Falta fecha de generacion con zona horaria") from exc
    if generated.utcoffset() != timedelta(hours=-6):
        raise ValueError("Se requiere generated_at_cdmx con desplazamiento -06:00")
    entries = snapshot.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Lista vacia o ausente")
    for index, item in enumerate(entries, 1):
        if not isinstance(item, dict) or any(
            not isinstance(item.get(key), str) or not item[key].strip()
            for key in ("lista", "nombre", "estatus")
        ):
            raise ValueError(f"Registro {index} incompleto (lista/nombre/estatus requeridos)")
        aliases = item.get("aliases", [])
        if not isinstance(aliases, list) or not all(
            isinstance(alias, str) for alias in aliases
        ):
            raise ValueError(f"Registro {index} con alias invalidos")
        if not isinstance(item.get("rfc", ""), str) or len(item.get("rfc", "")) > 128:
            raise ValueError(f"Registro {index} con RFC invalido")
    countries = snapshot.get("jurisdicciones_riesgo", {})
    if not isinstance(countries, dict) or not all(
        isinstance(v, str) for v in countries.values()
    ):
        raise ValueError("Se requiere un objeto de jurisdicciones")
    canonical = json.dumps(
        entries, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf8")
    if hashlib.sha256(canonical).hexdigest() != snapshot.get("sha256"):
        raise SnapshotIntegrityError(
            "Falta o no coincide el SHA-256 canonico de entries"
        )
    if snapshot.get("sha384") is not None:
        if hashlib.sha384(canonical).hexdigest() != snapshot.get("sha384"):
            raise SnapshotIntegrityError(
                "No coincide el SHA-384 canonico de entries"
            )


def provenance(snapshot: dict) -> dict:
    return {
        "watchlist": {
            "version": snapshot["version"],
            "demo": bool(snapshot.get("synthetic_fixture")),
            "generated_at_cdmx": snapshot.get("generated_at_cdmx"),
            "listas": sorted({e["lista"] for e in snapshot["entries"]}),
        }
    }


def install_snapshot(target: Path, raw: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        name = Path(staged.name)
    try:
        name.write_bytes(raw)
        name.replace(target)
    finally:
        name.unlink(missing_ok=True)
