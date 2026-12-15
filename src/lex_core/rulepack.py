"""Carga, validacion bitemporal e integridad SHA-256 de Rulepacks autocontenidos."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from lex_core.models import CorpusEntry, Rulepack

DEFAULT_DOMAIN = "inmobiliario-mx"
DEFAULT_VERSION = "2026.12.01"


class RulepackStaleError(Exception):
    """Error cuando la fecha evaluada cae fuera de la vigencia del Rulepack."""

    def __init__(
        self,
        version: str,
        fecha: date,
        vigencia_inicio: date,
        vigencia_fin: date,
    ) -> None:
        self.version = version
        self.fecha = fecha
        self.vigencia_inicio = vigencia_inicio
        self.vigencia_fin = vigencia_fin
        super().__init__(
            f"Rulepack {version} no vigente para {fecha.isoformat()} "
            f"(vigencia [{vigencia_inicio.isoformat()}, {vigencia_fin.isoformat()}))"
        )


def get_bundle_dir(path: Path | None = None) -> Path:
    """Devuelve el directorio del bundle vertical (por defecto inmobiliario-mx/2026.12.01)."""
    if path is not None:
        return path if path.is_dir() else path.parent
    return Path(__file__).resolve().parent / "rulepacks" / DEFAULT_DOMAIN / DEFAULT_VERSION


def _load_manifest(bundle_dir: Path) -> dict[str, Any]:
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest de rulepack no encontrado en {bundle_dir}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def load_rulepack(path: Path | None = None) -> Rulepack:
    """Carga params desde un directorio bundle o archivo JSON explicito."""
    if path is not None and path.is_file():
        raw = path.read_text(encoding="utf-8")
        return Rulepack.model_validate(json.loads(raw))

    bundle_dir = get_bundle_dir(path)
    manifest = _load_manifest(bundle_dir)
    params_path = bundle_dir / manifest.get("params_file", "params.json")
    return Rulepack.model_validate(json.loads(params_path.read_text(encoding="utf-8")))


def list_corpus_refs(rp_dir: Path | None = None) -> list[str]:
    """Lista las referencias normativas congeladas en el Rulepack."""
    bundle_dir = get_bundle_dir(rp_dir)
    manifest = _load_manifest(bundle_dir)
    return sorted(manifest.get("corpus_index", {}).keys())


def load_corpus_entry(ref: str, rp_dir: Path | None = None) -> CorpusEntry:
    """Carga un articulo congelado del corpus y verifica su SHA-256."""
    bundle_dir = get_bundle_dir(rp_dir)
    manifest = _load_manifest(bundle_dir)
    rel = manifest.get("corpus_index", {}).get(ref)
    if not rel:
        raise KeyError(f"Referencia no incluida en corpus del rulepack: {ref}")
    entry = CorpusEntry.model_validate(
        json.loads((bundle_dir / rel).read_text(encoding="utf-8"))
    )
    actual_sha = hashlib.sha256(entry.txt.encode("utf-8")).hexdigest()
    if actual_sha != entry.sha256:
        raise ValueError(f"Integridad SHA-256 invalida para {ref}")
    return entry


class SnapshotNotSyncedError(FileNotFoundError):
    """Error fail-closed cuando se solicita --watchlists auto sin corte sincronizado."""


def load_watchlist_bundle(
    rp_dir: Path | None = None,
    watchlists_path: Path | None = None,
    *,
    auto_path: Path | None = None,
) -> dict[str, Any]:
    """Carga listas locales: ruta explicita, 'auto' (fail-closed sin corte real) o demo."""
    if watchlists_path is not None:
        raw_arg = str(watchlists_path)
        if raw_arg == "auto":
            synced = auto_path if auto_path is not None else (Path.home() / ".glosador" / "watchlists" / "latest.json")
            if not synced.is_file():
                raise SnapshotNotSyncedError(
                    f"Sin corte sincronizado en {synced}. Ejecuta 'glosador sync lists' o pasa '--watchlists demo'."
                )
            parsed = json.loads(synced.read_text(encoding="utf-8"))
            if parsed.get("schema_version") == "glosador.watchlist_snapshot.v1":
                from lex_core.watchlists import validate_snapshot

                validate_snapshot(parsed)
            return parsed
        if raw_arg != "demo":
            return json.loads(watchlists_path.read_text(encoding="utf-8"))
    bundle_dir = get_bundle_dir(rp_dir)
    manifest = _load_manifest(bundle_dir)
    rel = manifest.get("watchlists_file", "watchlists/demo_watchlists.json")
    return json.loads((bundle_dir / rel).read_text(encoding="utf-8"))


def verify_rulepack_bundle(
    rp_dir: Path | None = None, *, fecha: date | None = None
) -> dict[str, Any]:
    """Verifica vigencia bitemporal, manifiesto, listas y SHA-256 de todo corpus/."""
    bundle_dir = get_bundle_dir(rp_dir)
    manifest = _load_manifest(bundle_dir)
    rp = load_rulepack(bundle_dir)
    assert_vigente(rp, fecha or date.today())

    refs = list_corpus_refs(bundle_dir)
    for ref in refs:
        load_corpus_entry(ref, bundle_dir)

    wl_data = load_watchlist_bundle(bundle_dir)
    return {
        "ok": True,
        "version": rp.version,
        "domain": manifest.get("domain", DEFAULT_DOMAIN),
        "vigencia_inicio": rp.vigencia_inicio.isoformat(),
        "vigencia_fin": rp.vigencia_fin.isoformat(),
        "corpus_verified": len(refs),
        "watchlist_entries": len(wl_data.get("entries", [])),
    }


def assert_vigente(rp: Rulepack, fecha: date) -> None:
    """Valida tempus regit actum: [vigencia_inicio, vigencia_fin)."""
    if not (rp.vigencia_inicio <= fecha < rp.vigencia_fin):
        raise RulepackStaleError(rp.version, fecha, rp.vigencia_inicio, rp.vigencia_fin)
