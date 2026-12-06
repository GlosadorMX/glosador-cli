"""Motor local reutilizable de screening KYC (RFC exacto + fuzzy de nombres + jurisdicciones)."""

from __future__ import annotations

import difflib
import re
import unicodedata
from datetime import date
from typing import Any

from lex_core.models import Dictamen, Fundamento, Rulepack, ScreenTarget, WatchlistMatch
from lex_core.rulepack import assert_vigente

_NOISE_TOKENS = {
    "sa", "de", "cv", "sapi", "srl", "sc", "ac", "sab", "ltd", "llc", "inc", "corp",
    "lic", "ing", "dr", "don", "dona", "baron", "condesa", "lord", "archiduque",
    "excelentisimo", "sr", "sra", "el", "la", "los", "las", "del", "y",
}

_BLOCK_LISTS = {
    "SAT_69B", "SAT_49_BIS", "OFAC_SLS", "ONU_UNSC", "PDN_S3P", "PDN_S3S", "WORLD_BANK",
}

_FUND_CATALOG: dict[str, Fundamento] = {
    "cff:69-B": Fundamento(doc="cff", art="69-B", dof="09-04-2026", corpus_ref="cff:69-B"),
    "cff:69-B_Bis": Fundamento(doc="cff", art="69-B Bis", dof="09-04-2026", corpus_ref="cff:69-B_Bis"),
    "cff:49_Bis": Fundamento(doc="cff", art="49 Bis fracc. X", dof="09-04-2026", corpus_ref="cff:49_Bis"),
    "cff:69": Fundamento(doc="cff", art="69", dof="09-04-2026", corpus_ref="cff:69"),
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
) -> Dictamen:
    """Cruza titular, vinculados y jurisdicciones contra listas locales (0 PII a la nube)."""
    if fecha is not None:
        assert_vigente(rp, fecha)

    entries = watchlists.get("entries", [])
    risk_jurs = {k.upper(): v for k, v in watchlists.get("jurisdicciones_riesgo", {}).items()}

    candidates = _collect_candidates(target)
    matches: list[WatchlistMatch] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    for cand_name, cand_rfc, rol in candidates:
        norm_cand_rfc = normalize_rfc(cand_rfc)
        norm_cand_name = normalize_name(cand_name)

        for entry in entries:
            lista = str(entry.get("lista", "WATCHLIST"))
            entry_rfc = normalize_rfc(str(entry.get("rfc", "")))
            entry_name = str(entry.get("nombre", ""))
            entry_aliases = [entry_name, *[str(a) for a in entry.get("aliases", []) if a]]
            estatus = str(entry.get("estatus", ""))
            oficio = str(entry.get("oficio_dof", ""))
            fund_ref = str(entry.get("fund_ref", "lfpiorpi:18"))

            if norm_cand_rfc and entry_rfc and norm_cand_rfc == entry_rfc:
                key = (lista, "rfc_exact", entry_name, rol)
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
                mtype = "name_exact"
            elif best_score >= threshold:
                mtype = "name_fuzzy"
            else:
                continue

            key = (lista, mtype, entry_name, rol)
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
            key = ("GAFI_REFIPRE", "jurisdiction", code, rol)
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
            calc={"checked_identities": len(candidates), "threshold": threshold, "matches": []},
        )

    has_exact_block = any(
        m.match_type in {"rfc_exact", "name_exact"} and m.lista in _BLOCK_LISTS
        for m in matches
    )
    has_fuzzy = any(m.match_type == "name_fuzzy" for m in matches)

    code = "SCREEN_BLOCK_HIT" if has_exact_block else "SCREEN_REVIEW_HIT"
    sev = "BLOCK" if has_exact_block else "WARN"

    funds: list[Fundamento] = []
    seen_f: set[str] = set()
    for m in matches:
        f = _FUND_CATALOG.get(m.fund_ref)
        if f and f.art not in seen_f:
            seen_f.add(f.art)
            funds.append(f)
    if "18 fracc. I y VII" not in seen_f:
        funds.append(_FUND_CATALOG["lfpiorpi:18"])
    if any(m.lista in {"OFAC_SLS", "PDN_S3S", "PDN_S3P"} for m in matches):
        funds.append(_FUND_CATALOG["lfpiorpi:38"])

    acts: list[str] = []
    if has_exact_block:
        acts.append(
            "Coincidencia exacta en lista restrictiva/sanciones: detener avance comercial en semaforo opaco (Art. 38) y escalar a Oficial de Cumplimiento."
        )
    if has_fuzzy:
        acts.append(
            "Coincidencia fuzzy detectada: verificar homonimia manualmente (CURP/pasaporte/fecha de nacimiento) antes de rechazar o reportar."
        )
    if not has_exact_block and not has_fuzzy:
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
        calc={
            "checked_identities": len(candidates),
            "threshold": threshold,
            "matches": [m.model_dump(mode="json") for m in matches],
        },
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

        # Extrae posibles codigos de pais de jurisdiccion_constitucion (ej. "PA -> CY" o "MX-QR -> VG (BVI)")
        raw_jur = str(c.get("jurisdiccion_constitucion", ""))
        jurs = [
            tok.split("-")[0]
            for tok in re.findall(r"\b[A-Z]{2}(?:-[A-Z]{2,4})?\b", raw_jur)
        ]
        # Si incluye nombre base antes de parentesis (ej. compradora formal), agregar como alias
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
