"""Evaluacion unificada local de lotes CRM (PLD + Fiscal + Listas + BC + NOM-247 + LFPDPPP + Semaforo Opaco)."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any, Sequence

from lex_core.beneficial_owner import check_bc
from lex_core.compliance import check_fiscal, check_tx
from lex_core.models import (
    BcInput,
    Dictamen,
    FiscalInput,
    Nom247Input,
    PolicyStance,
    PrivacidadInput,
    Rulepack,
    TxInput,
)
from lex_core.nom247_privacidad import check_nom247, check_privacidad
from lex_core.screening import extract_targets_from_crm, screen_target

_SEV_RANK = {"INFO": 0, "WARN": 1, "BLOCK": 2}
_ALL_MODULES: tuple[str, ...] = ("pld_tx", "fiscal", "screening", "bc", "nom247", "privacidad")


def evaluate_crm_batch(
    crm_data: dict[str, Any],
    rp: Rulepack,
    watchlists: dict[str, Any],
    *,
    stance: PolicyStance = "conservadora",
    threshold: float = 0.78,
    checks_enabled: Sequence[str] | None = None,
    internal_alert_pct: int = 100,
    profile_name: str | None = None,
    crm_format_used: str = "native",
) -> dict[str, Any]:
    """Evalua cada prospecto del CRM en local aplicando Patron Semaforo Opaco (Art. 38)."""
    clientes = crm_data.get("clientes") or []
    targets_by_id = {t.id: t for t in extract_targets_from_crm(crm_data)}
    active_checks = list(dict.fromkeys(checks_enabled or _ALL_MODULES))
    enabled_set = set(active_checks)

    items: list[dict[str, Any]] = []
    blocked = 0
    warnings = 0
    clean = 0

    for c in clientes:
        cid = str(c.get("id", "CLI"))
        tx_model = TxInput.model_validate(c["tx_input"])
        dictamenes: list[Dictamen] = []

        if "pld_tx" in enabled_set:
            d_tx = check_tx(tx_model, rp)
            dictamenes.append(d_tx)
            if internal_alert_pct < 100 and d_tx.ok:
                umbral_mxn = Decimal(rp.pld.umbral_aviso_uma) * rp.uma_mxn
                trigger_mxn = umbral_mxn * Decimal(internal_alert_pct) / Decimal(100)
                acumulado_mxn = Decimal(str(d_tx.calc.get("acumulado_6m_mxn", tx_model.monto_mxn)))
                if acumulado_mxn >= trigger_mxn:
                    dictamenes.append(
                        Dictamen(
                            ok=False,
                            code="PLD_ALERTA_PREVENTIVA_INTERNA",
                            sev="WARN",
                            fund=[rp.pld.fund_aviso_v],
                            act=[
                                f"Acumulado alcanza {internal_alert_pct}% del umbral preventivo interno; "
                                "integrar expediente KYC con anticipacion."
                            ],
                            rp=rp.version,
                            hso=True,
                            disclaimer=rp.disclaimer,
                            calc={"internal_alert_pct": internal_alert_pct, "trigger_mxn": float(trigger_mxn)},
                        )
                    )

        if "fiscal" in enabled_set and "fiscal_input" in c and c["fiscal_input"] is not None:
            fi_raw = dict(c["fiscal_input"])
            fi_raw.setdefault("stance", stance)
            fi_model = FiscalInput.model_validate(fi_raw)
            dictamenes.append(check_fiscal(fi_model, rp))

        if "bc" in enabled_set and "bc_graph" in c and c["bc_graph"] is not None:
            bc_raw = dict(c["bc_graph"])
            bc_raw.setdefault("stance", stance)
            bc_model = BcInput.model_validate(bc_raw)
            dictamenes.append(check_bc(bc_model, rp))

        matches: list[dict[str, Any]] = []
        if "screening" in enabled_set:
            target = targets_by_id[cid]
            d_screen = screen_target(
                target, watchlists, rp, threshold=threshold, fecha=tx_model.fecha
            )
            dictamenes.append(d_screen)
            matches = d_screen.calc.get("matches", [])

        if "nom247" in enabled_set and "nom247_input" in c and c["nom247_input"] is not None:
            nom_model = Nom247Input.model_validate(c["nom247_input"])
            dictamenes.append(check_nom247(nom_model, rp))

        if "privacidad" in enabled_set and "privacidad_input" in c and c["privacidad_input"] is not None:
            priv_model = PrivacidadInput.model_validate(c["privacidad_input"])
            dictamenes.append(check_privacidad(priv_model, rp))

        worst_sev = max((d.sev for d in dictamenes), key=lambda s: _SEV_RANK[s], default="INFO")
        if worst_sev == "BLOCK":
            blocked += 1
            pub_status = "BLOCKED"
            pub_msg = "Operacion detenida: requiere validacion de Cumplimiento antes de avanzar."
        elif worst_sev == "WARN":
            warnings += 1
            pub_status = "REVIEW"
            pub_msg = "Requiere integracion adicional de expediente y revision de Cumplimiento."
        else:
            clean += 1
            pub_status = "ALLOWED"
            pub_msg = "Operacion habilitada dentro de parametros preventivos."

        codes = [d.code for d in dictamenes if not d.ok] or ["ALLOWED"]
        forks = [f.model_dump(mode="json") for d in dictamenes for f in d.forks]
        fund_refs = sorted(
            {f.corpus_ref or f"{f.doc}:{f.art}" for d in dictamenes for f in d.fund}
        )
        actions: list[str] = []
        for d in dictamenes:
            if not d.ok:
                for act_line in d.act:
                    if act_line not in actions:
                        actions.append(act_line)

        glosador_links: list[dict[str, str]] = []
        seen_links: set[str] = set()
        for d in dictamenes:
            if not d.ok:
                for f in d.fund:
                    ref_key = f.corpus_ref or f"{f.doc}:{f.art}"
                    if ref_key in seen_links:
                        continue
                    seen_links.add(ref_key)
                    raw_url = getattr(f, "url", None) or ""
                    url = str(raw_url).strip() or f"https://glosador.com.mx/biblioteca/{f.doc}"
                    glosador_links.append(
                        {
                            "ref": ref_key,
                            "doc": f.doc,
                            "art": f.art,
                            "dof": f.dof,
                            "url": url,
                        }
                    )

        reserved_matches = [
            {
                "lista": str(m.get("lista") or ""),
                "match_type": str(m.get("match_type") or ""),
                "score": m.get("score"),
                "estatus": str(m.get("estatus") or ""),
                "oficio_dof": str(m.get("oficio_dof") or ""),
                "rol": str(m.get("rol") or "titular"),
            }
            for m in matches
        ]

        audit_seed = f"{rp.version}:{cid}:{tx_model.fecha.isoformat()}:{pub_status}:{','.join(codes)}"
        audit_id = f"aud_{hashlib.sha256(audit_seed.encode('utf-8')).hexdigest()[:12]}"

        items.append({
            "id": cid,
            "nombre": c.get("nombre_rimbombante"),
            "ok": worst_sev == "INFO",
            "sev": worst_sev,
            "public_gate": {"status": pub_status, "msg": pub_msg},
            "crm_patch": {
                "external_id": cid,
                "glosador_gate_status": pub_status,
                "glosador_gate_msg": pub_msg,
                "glosador_rulepack_version": rp.version,
                "glosador_profile": profile_name or "default",
                "glosador_audit_id": audit_id,
                "glosador_checked_at": tx_model.fecha.isoformat(),
            },
            "compliance_channel": {
                "codes": codes,
                "listas": sorted({m["lista"] for m in matches}),
                "matches": reserved_matches,
                "actions": actions,
                "forks": forks,
                "fund_refs": fund_refs,
                "glosador_links": glosador_links,
            },
        })

    overall_sev = "BLOCK" if blocked > 0 else ("WARN" if warnings > 0 else "INFO")
    overall_code = (
        "CRM_BLOCK_HITS" if blocked > 0 else ("CRM_REVIEW_HITS" if warnings > 0 else "ALLOWED")
    )
    return {
        "ok": blocked == 0 and warnings == 0,
        "code": overall_code,
        "sev": overall_sev,
        "total": len(items),
        "blocked": blocked,
        "warnings": warnings,
        "clean": clean,
        "stance": stance,
        "rp": rp.version,
        "profile": profile_name,
        "crm_format": crm_format_used,
        "checks_enabled": active_checks,
        "hso": True,
        "disclaimer": rp.disclaimer,
        "items": items,
    }
