"""Evaluacion unificada local de lotes CRM (PLD + Fiscal + Listas + Semaforo Opaco)."""

from __future__ import annotations

from typing import Any

from lex_core.beneficial_owner import check_bc
from lex_core.compliance import check_fiscal, check_tx
from lex_core.models import BcInput, FiscalInput, PolicyStance, Rulepack, TxInput
from lex_core.screening import extract_targets_from_crm, screen_target

_SEV_RANK = {"INFO": 0, "WARN": 1, "BLOCK": 2}


def evaluate_crm_batch(
    crm_data: dict[str, Any],
    rp: Rulepack,
    watchlists: dict[str, Any],
    *,
    stance: PolicyStance = "conservadora",
    threshold: float = 0.78,
) -> dict[str, Any]:
    """Evalua cada prospecto del CRM en local aplicando Patron Semaforo Opaco (Art. 38)."""
    clientes = crm_data.get("clientes") or []
    targets_by_id = {t.id: t for t in extract_targets_from_crm(crm_data)}

    items: list[dict[str, Any]] = []
    blocked = 0
    warnings = 0
    clean = 0

    for c in clientes:
        cid = str(c.get("id", "CLI"))
        tx_model = TxInput.model_validate(c["tx_input"])
        d_tx = check_tx(tx_model, rp)

        dictamenes = [d_tx]
        if "fiscal_input" in c and c["fiscal_input"] is not None:
            fi_raw = dict(c["fiscal_input"])
            fi_raw.setdefault("stance", stance)
            fi_model = FiscalInput.model_validate(fi_raw)
            dictamenes.append(check_fiscal(fi_model, rp))

        if "bc_graph" in c and c["bc_graph"] is not None:
            bc_raw = dict(c["bc_graph"])
            bc_raw.setdefault("stance", stance)
            bc_model = BcInput.model_validate(bc_raw)
            dictamenes.append(check_bc(bc_model, rp))

        target = targets_by_id[cid]
        d_screen = screen_target(
            target, watchlists, rp, threshold=threshold, fecha=tx_model.fecha
        )
        dictamenes.append(d_screen)

        worst_sev = max((d.sev for d in dictamenes), key=lambda s: _SEV_RANK[s])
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

        matches = d_screen.calc.get("matches", [])
        forks = [f.model_dump(mode="json") for d in dictamenes for f in d.forks]
        fund_refs = sorted(
            {f.corpus_ref or f"{f.doc}:{f.art}" for d in dictamenes for f in d.fund}
        )

        items.append({
            "id": cid,
            "nombre": c.get("nombre_rimbombante"),
            "ok": worst_sev == "INFO",
            "sev": worst_sev,
            "public_gate": {"status": pub_status, "msg": pub_msg},
            "compliance_channel": {
                "codes": [d.code for d in dictamenes if not d.ok] or ["ALLOWED"],
                "listas": sorted({m["lista"] for m in matches}),
                "forks": forks,
                "fund_refs": fund_refs,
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
        "hso": True,
        "disclaimer": rp.disclaimer,
        "items": items,
    }
