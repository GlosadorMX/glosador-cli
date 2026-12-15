"""Motor local reutilizable de screening KYC (RFC exacto + fuzzy + matriz CFF + indice O(1))."""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Literal, Sequence

from lex_core.models import Dictamen, Fundamento, Rulepack, ScreenTarget, WatchlistMatch
from lex_core.rulepack import assert_vigente

_NOISE_TOKENS = {
    "sa", "de", "cv", "sapi", "srl", "sc", "ac", "sab", "ltd", "llc", "inc", "corp",
    "lic", "ing", "dr", "don", "dona", "baron", "condesa", "lord", "archiduque",
    "excelentisimo", "sr", "sra", "el", "la", "los", "las", "del", "y",
}

_BLOCK_LISTS: frozenset[str] = frozenset(
    {
        "SAT_69B",
        "SAT_69B_BIS",
        "SAT_49_BIS",
        "SAT_69_SENTENCIAS",
        "OFAC_SLS",
        "OFAC_CONS",
        "US_CSL",
        "ONU_UNSC",
        "UE_FSF",
        "UK_OFSI",
        "WORLD_BANK",
        "BID_SANCIONADOS",
        "PDN_S3P",
        "PDN_S3S",
        "UIF_LPB",
    }
)

_CLEARED_69B_STATUSES: frozenset[str] = frozenset(
    {"desvirtuado", "sentencia_favorable"}
)
_WARN_69B_STATUSES: frozenset[str] = frozenset({"presunto"})
_INFO_ONLY_LISTS: frozenset[str] = frozenset({"SAT_69_CONDONADOS"})
_WARN_ONLY_LISTS: frozenset[str] = frozenset(
    {
        "SAT_69",
        "SAT_69_NO_LOCALIZADO",
        "SAT_69_FIRMES",
        "SAT_69_EXIGIBLES",
        "SAT_69_CANCELADOS",
        "GAFI_REFIPRE",
    }
)

_FUND_CATALOG: dict[str, Fundamento] = {
    "cff:69-B": Fundamento(doc="cff", art="69-B", dof="09-04-2026", corpus_ref="cff:69-B"),
    "cff:69-B_Bis": Fundamento(doc="cff", art="69-B Bis", dof="09-04-2026", corpus_ref="cff:69-B_Bis"),
    "cff:49_Bis": Fundamento(doc="cff", art="49 Bis fracc. X", dof="09-04-2026", corpus_ref="cff:49_Bis"),
    "cff:69": Fundamento(doc="cff", art="69", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_no_localizado": Fundamento(doc="cff", art="69 parr. 12 fracc. VI", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_sentencias": Fundamento(doc="cff", art="69 parr. 12 fracc. III", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_firmes": Fundamento(doc="cff", art="69 parr. 12 fracc. I", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_exigibles": Fundamento(doc="cff", art="69 parr. 12 fracc. II", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_cancelados": Fundamento(doc="cff", art="69 parr. 12 fracc. IV", dof="09-04-2026", corpus_ref="cff:69"),
    "cff:69_condonados": Fundamento(doc="cff", art="69 parr. 12 fracc. V", dof="09-04-2026", corpus_ref="cff:69"),
    "lfpiorpi:18": Fundamento(doc="lfpiorpi", art="18 fracc. I y VII", dof="16-07-2025", corpus_ref="lfpiorpi:18"),
    "lfpiorpi:38": Fundamento(doc="lfpiorpi", art="38", dof="16-07-2025", corpus_ref="lfpiorpi:38"),
}


def normalize_name(text: str) -> str:
    """Normaliza acentos, puntuacion y particulas societarias/titulos para cruce."""
    ascii_text = unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", ascii_text.lower())
    tokens = [t for t in cleaned.split() if t and t not in _NOISE_TOKENS]
    return " ".join(tokens)


def normalize_rfc(rfc: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", rfc.upper().strip())


def _normalize_status(estatus: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(estatus or "").strip().lower()).strip("_")


def classify_match_severity(match: WatchlistMatch) -> Literal["INFO", "WARN", "BLOCK"]:
    """Matriz juridica determinista (lista, estatus, match_type) -> severidad."""
    norm_status = _normalize_status(match.estatus)
    if match.lista in _INFO_ONLY_LISTS:
        return "INFO"
    if match.lista in {"SAT_69B", "SAT_69B_BIS"}:
        if norm_status in _CLEARED_69B_STATUSES:
            return "INFO"
        if norm_status in _WARN_69B_STATUSES:
            return "WARN"
    if match.match_type in {"rfc_exact", "name_exact"} and match.lista in _BLOCK_LISTS:
        return "BLOCK"
    if match.lista in _WARN_ONLY_LISTS or match.match_type in {"name_fuzzy", "jurisdiction"}:
        return "WARN"
    return "WARN"


def name_similarity(a: str, b: str) -> float:
    """Similitud hibrida para detectar homonimias e iniciales (0.0 a 1.0)."""
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    ta = [t for t in na.split() if len(t) > 1]
    tb = [t for t in nb.split() if len(t) > 1]
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    sorted_seq = difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()

    set_a, set_b = set(ta), set(tb)
    if set_a and set_b:
        shorter = min(len(set_a), len(set_b))
        overlap = len(set_a & set_b) / shorter if shorter >= 2 else 0.0
    else:
        overlap = 0.0
    return round(max(seq, sorted_seq, 0.9 * overlap), 4)


def _trigrams(text: str) -> set[str]:
    padded = f" {text} "
    if len(padded) < 3:
        return {padded} if text else set()
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


class WatchlistSearchIndex:
    """Indice en RAM O(1) por RFC + prefijo k-anonymity + pre-filtro de tokens/trigramas."""

    def __init__(self, entries: Sequence[dict[str, Any]]) -> None:
        self.entries: list[dict[str, Any]] = list(entries)
        self.by_rfc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.by_rfc_sha256_prefix5: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.by_token: dict[str, set[int]] = defaultdict(set)
        self.by_trigram: dict[str, set[int]] = defaultdict(set)
        self._prepared: list[tuple[dict[str, Any], str, list[str]]] = []

        for idx, entry in enumerate(self.entries):
            if not isinstance(entry, dict):
                continue
            entry_rfc = normalize_rfc(str(entry.get("rfc", "")))
            if entry_rfc:
                self.by_rfc[entry_rfc].append(entry)
                digest = hashlib.sha256(entry_rfc.encode("utf-8")).hexdigest()
                self.by_rfc_sha256_prefix5[digest[:5]].append(
                    {
                        "rfc_sha256": digest,
                        "lista": str(entry.get("lista", "WATCHLIST")),
                        "estatus": str(entry.get("estatus", "")),
                        "oficio_dof": str(entry.get("oficio_dof", "")),
                        "fecha_dof": str(entry.get("fecha_dof", "")),
                        "fund_ref": str(entry.get("fund_ref", "lfpiorpi:18")),
                    }
                )
            names = [str(entry.get("nombre", "")), *[str(a) for a in entry.get("aliases", []) if a]]
            self._prepared.append((entry, entry_rfc, names))
            for raw_n in names:
                norm_n = normalize_name(raw_n)
                if not norm_n:
                    continue
                for tok in norm_n.split():
                    if len(tok) >= 3:
                        self.by_token[tok].add(idx)
                for tri in _trigrams(norm_n):
                    self.by_trigram[tri].add(idx)

    def lookup_rfc_k_anon(self, prefix5_hex: str) -> list[dict[str, Any]]:
        """Devuelve cubeta de hashes SHA-256 que inician con prefix5_hex sin conocer el RFC."""
        clean = str(prefix5_hex or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{5}", clean):
            raise ValueError("El prefijo k-anonymity requiere exactamente 5 hex chars [0-9a-f].")
        return list(self.by_rfc_sha256_prefix5.get(clean, ()))

    def candidate_entries(self, norm_cand_rfc: str, norm_cand_name: str, *, max_fuzzy_candidates: int = 180) -> list[dict[str, Any]]:
        if len(self.entries) <= 64:
            return self.entries
        seen_ids: set[int] = set()
        selected: list[dict[str, Any]] = []
        if norm_cand_rfc:
            for e in self.by_rfc.get(norm_cand_rfc, ()):
                eid = id(e)
                if eid not in seen_ids:
                    seen_ids.add(eid)
                    selected.append(e)
        if not norm_cand_name:
            return selected

        scores: dict[int, int] = defaultdict(int)
        for tok in norm_cand_name.split():
            if len(tok) >= 3:
                for idx in self.by_token.get(tok, ()):
                    scores[idx] += 4
        for tri in _trigrams(norm_cand_name):
            for idx in self.by_trigram.get(tri, ()):
                scores[idx] += 1

        if not scores:
            return selected
        top_indices = sorted(scores, key=lambda idx: scores[idx], reverse=True)[:max_fuzzy_candidates]
        for idx in top_indices:
            e = self.entries[idx]
            eid = id(e)
            if eid not in seen_ids:
                seen_ids.add(eid)
                selected.append(e)
        return selected


def _collect_candidates(target: ScreenTarget) -> list[tuple[str, str, str]]:
    """Devuelve lista de (nombre, rfc, rol) del titular, aliases y vinculados."""
    out: list[tuple[str, str, str]] = [(target.nombre, target.rfc, "titular")]
    for alias in target.aliases:
        if alias:
            out.append((alias, "", "alias"))
    for rel in target.entidades_vinculadas:
        if isinstance(rel, dict) and rel.get("nombre"):
            out.append((str(rel["nombre"]), str(rel.get("rfc", "")), str(rel.get("rol", "vinculado"))))
    return out


def _collect_jurisdictions(target: ScreenTarget) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    for j in target.jurisdicciones:
        code = j.strip().upper()
        if code:
            seen.append((code, "titular"))
    for rel in target.entidades_vinculadas:
        if isinstance(rel, dict) and rel.get("jurisdiccion"):
            code = str(rel["jurisdiccion"]).strip().upper()
            if code:
                seen.append((code, str(rel.get("rol", "vinculado"))))
    return seen


def screen_target(
    target: ScreenTarget,
    watchlists: dict[str, Any],
    rp: Rulepack,
    *,
    threshold: float = 0.78,
    fecha: date | None = None,
    search_index: WatchlistSearchIndex | None = None,
    local_watchlists_paths: Sequence[Path | str] | None = None,
) -> Dictamen:
    """Cruza titular, vinculados y jurisdicciones contra listas locales (0 PII a la nube)."""
    import json

    if fecha is not None:
        assert_vigente(rp, fecha)

    base_entries = list(watchlists.get("entries", []))
    local_hashes: list[dict[str, str]] = []
    local_extra_entries: list[dict[str, Any]] = []
    if local_watchlists_paths:
        for lp in local_watchlists_paths:
            p = Path(lp)
            raw_bytes = p.read_bytes()
            local_hashes.append(
                {
                    "filename": p.name,
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                }
            )
            parsed_local = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(parsed_local, dict):
                local_extra_entries.extend(
                    e for e in parsed_local.get("entries", []) if isinstance(e, dict)
                )
            elif isinstance(parsed_local, list):
                local_extra_entries.extend(e for e in parsed_local if isinstance(e, dict))

    risk_jurs = {k.upper(): v for k, v in watchlists.get("jurisdicciones_riesgo", {}).items()}
    idx = search_index or (WatchlistSearchIndex(base_entries) if len(base_entries) > 64 else None)

    candidates = _collect_candidates(target)
    matches: list[WatchlistMatch] = []
    seen_keys: set[tuple[str, str, str, str, str]] = set()

    for cand_name, cand_rfc, rol in candidates:
        norm_cand_rfc = normalize_rfc(cand_rfc)
        norm_cand_name = normalize_name(cand_name)

        cand_pool = (
            idx.candidate_entries(norm_cand_rfc, norm_cand_name)
            if idx is not None
            else base_entries
        )
        if local_extra_entries:
            cand_pool = list(cand_pool) + local_extra_entries

        for entry in cand_pool:
            lista = str(entry.get("lista", "WATCHLIST"))
            entry_rfc = normalize_rfc(str(entry.get("rfc", "")))
            entry_name = str(entry.get("nombre", ""))
            entry_aliases = [entry_name, *[str(a) for a in entry.get("aliases", []) if a]]
            estatus = str(entry.get("estatus", ""))
            oficio = str(entry.get("oficio_dof", ""))
            fund_ref = str(entry.get("fund_ref", "lfpiorpi:18"))

            if norm_cand_rfc and entry_rfc and norm_cand_rfc == entry_rfc:
                key = (lista, "rfc_exact", entry_name, estatus, rol)
                if key not in seen_keys:
                    seen_keys.add(key)
                    matches.append(
                        WatchlistMatch(
                            lista=lista,
                            match_type="rfc_exact",
                            score=1.0,
                            query_value=norm_cand_rfc,
                            matched_name=entry_name,
                            matched_rfc=entry_rfc,
                            estatus=estatus,
                            oficio_dof=oficio,
                            rol=rol,
                            fund_ref=fund_ref,
                        )
                    )
                continue

            if not norm_cand_name:
                continue

            best_score = 0.0
            for alias_name in entry_aliases:
                sc = name_similarity(cand_name, alias_name)
                if sc > best_score:
                    best_score = sc

            if best_score >= 0.999:
                mtype: Literal["name_exact", "name_fuzzy"] = "name_exact"
            elif best_score >= threshold:
                mtype = "name_fuzzy"
            else:
                continue

            key = (lista, mtype, entry_name, estatus, rol)
            if key not in seen_keys:
                seen_keys.add(key)
                matches.append(
                    WatchlistMatch(
                        lista=lista,
                        match_type=mtype,
                        score=best_score,
                        query_value=cand_name,
                        matched_name=entry_name,
                        matched_rfc=entry_rfc,
                        estatus=estatus,
                        oficio_dof=oficio,
                        rol=rol,
                        fund_ref=fund_ref,
                    )
                )

    for code, rol in _collect_jurisdictions(target):
        if code in risk_jurs:
            key = ("GAFI_REFIPRE", "jurisdiction", code, "jurisdiccion_riesgo", rol)
            if key not in seen_keys:
                seen_keys.add(key)
                matches.append(
                    WatchlistMatch(
                        lista="GAFI_REFIPRE",
                        match_type="jurisdiction",
                        score=1.0,
                        query_value=code,
                        matched_name=str(risk_jurs[code]),
                        estatus="jurisdiccion_riesgo",
                        oficio_dof="GAFI/REFIPRE",
                        rol=rol,
                        fund_ref="lfpiorpi:18",
                    )
                )

    calc_meta: dict[str, Any] = {
        "checked_identities": len(candidates),
        "threshold": threshold,
        "matches": [m.model_dump(mode="json") for m in matches],
    }
    if local_hashes:
        calc_meta["local_watchlists_sha256"] = local_hashes

    if not matches:
        return Dictamen(
            ok=True,
            code="ALLOWED",
            sev="INFO",
            fund=[_FUND_CATALOG["lfpiorpi:18"]],
            act=["Sin coincidencias en listas SAT, sanciones ni padrones anticorrupcion locales."],
            rp=rp.version,
            hso=True,
            disclaimer=rp.disclaimer,
            calc=calc_meta,
        )

    severities = [classify_match_severity(m) for m in matches]
    has_block = "BLOCK" in severities
    has_warn = "WARN" in severities
    has_fuzzy = any(
        m.match_type == "name_fuzzy" and sev != "INFO"
        for m, sev in zip(matches, severities)
    )

    funds: list[Fundamento] = []
    seen_f: set[str] = set()
    for m in matches:
        f = _FUND_CATALOG.get(m.fund_ref)
        if f and f.art not in seen_f:
            seen_f.add(f.art)
            funds.append(f)
    if "18 fracc. I y VII" not in seen_f:
        funds.append(_FUND_CATALOG["lfpiorpi:18"])
    if any(m.lista in {"OFAC_SLS", "OFAC_CONS", "US_CSL", "ONU_UNSC", "UE_FSF", "UK_OFSI", "PDN_S3S", "PDN_S3P"} for m in matches):
        funds.append(_FUND_CATALOG["lfpiorpi:38"])

    if not has_block and not has_warn:
        return Dictamen(
            ok=True,
            code="SCREEN_HISTORY_CLEARED",
            sev="INFO",
            fund=funds,
            act=[
                "Registro historico aclarado o no sancionatorio (ej. Art. 69-B/69-B Bis desvirtuado/sentencia favorable o Art. 69 condonado): no procede bloqueo; conservar oficio DOF en expediente."
            ],
            rp=rp.version,
            hso=True,
            disclaimer=rp.disclaimer,
            calc=calc_meta,
        )

    code = "SCREEN_BLOCK_HIT" if has_block else "SCREEN_REVIEW_HIT"
    sev: Literal["WARN", "BLOCK"] = "BLOCK" if has_block else "WARN"

    acts: list[str] = []
    if has_block:
        acts.append(
            "Coincidencia exacta en lista restrictiva/sanciones: detener avance comercial en semaforo opaco (Art. 38) y escalar a Oficial de Cumplimiento."
        )
    if has_fuzzy:
        acts.append(
            "Coincidencia fuzzy detectada: verificar homonimia manualmente (CURP/pasaporte/fecha de nacimiento) antes de rechazar o reportar."
        )
    if not has_block and not has_fuzzy:
        acts.append(
            "Alertas de riesgo o lista fiscal detectadas: aplicar debida diligencia reforzada (EBR) y documentar soporte."
        )

    return Dictamen(
        ok=False,
        code=code,
        sev=sev,
        fund=funds,
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc=calc_meta,
    )


def extract_targets_from_crm(crm_data: dict[str, Any]) -> list[ScreenTarget]:
    """Adapta registros de crm_clientes_dificiles.json a objetivos de screening."""
    targets: list[ScreenTarget] = []
    for c in crm_data.get("clientes", []):
        est = c.get("estructura_societaria") or {}
        vinculados: list[dict[str, Any]] = []
        if isinstance(est.get("asociado_riesgo"), dict):
            ar = est["asociado_riesgo"]
            vinculados.append({
                "nombre": ar.get("razon_social", ""),
                "rfc": ar.get("rfc_ficticio", ""),
                "rol": "asociado_aenp",
            })
        for key, rol in (
            ("fideicomisario", "fideicomisario"),
            ("holding_superior", "holding"),
            ("vehiculo_comprador", "vehiculo"),
            ("accionista_100", "accionista"),
            ("director_nominativo", "director_nominativo"),
        ):
            if isinstance(est.get(key), str) and est[key].strip():
                vinculados.append({"nombre": est[key].strip(), "rfc": "", "rol": rol})

        raw_jur = str(c.get("jurisdiccion_constitucion", ""))
        jurs = [
            tok.split("-")[0]
            for tok in re.findall(r"\b[A-Z]{2}(?:-[A-Z]{2,4})?\b", raw_jur)
        ]
        raw_name = str(c.get("nombre_rimbombante", ""))
        base_name = raw_name.split("(")[0].strip()
        aliases = [base_name] if base_name and base_name != raw_name else []

        targets.append(
            ScreenTarget(
                id=str(c.get("id", "TARGET")),
                nombre=raw_name,
                rfc=str(c.get("rfc_ficticio", "")),
                aliases=aliases,
                jurisdicciones=jurs,
                entidades_vinculadas=vinculados,
            )
        )
    return targets
