"""Motor local para grafo de Beneficiario Controlador (LFPIORPI >=25% vs CFF >15%)."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from lex_core.models import (
    BcInput,
    BcNode,
    Dictamen,
    Fundamento,
    InterpretiveFork,
    Rulepack,
)
from lex_core.rulepack import assert_vigente

_Q2 = Decimal("0.01")


def check_bc(inp: BcInput, rp: Rulepack) -> Dictamen:
    """Resuelve grafo societario/fideicomiso y detecta canario C-01 (empate 25% vs >15%)."""
    assert_vigente(rp, inp.fecha)

    nodes_by_id: dict[str, BcNode] = {n.id: n for n in inp.nodes}
    if inp.root_id not in nodes_by_id:
        raise ValueError(f"root_id '{inp.root_id}' no existe en nodes")

    incoming: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    for e in inp.edges:
        incoming[e.child_id].append((e.parent_id, e.pct))

    # Recorrido descendente desde root_id hacia sus duenos/partes (child -> parent).
    pct_by_node: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    jurisdicciones: set[str] = {nodes_by_id[inp.root_id].jurisdiccion}

    def _walk(node_id: str, weight: Decimal, visited: set[str]) -> None:
        node = nodes_by_id.get(node_id)
        if node is None:
            return
        jurisdicciones.add(node.jurisdiccion)
        if node.tipo == "persona_fisica" and node_id != inp.root_id:
            pct_by_node[node_id] += weight
        for parent_id, pct in incoming.get(node_id, []):
            if parent_id in visited:
                continue
            next_weight = (weight * pct / Decimal("100"))
            _walk(parent_id, next_weight, visited | {parent_id})

    _walk(inp.root_id, Decimal("100"), {inp.root_id})

    # Caso directo: si el propio root es persona fisica sin aristas entrantes.
    if not incoming.get(inp.root_id) and nodes_by_id[inp.root_id].tipo == "persona_fisica":
        pct_by_node[inp.root_id] = Decimal("100")

    group_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for nid, pct in pct_by_node.items():
        grp = nodes_by_id[nid].grupo_familiar.strip()
        if grp:
            group_totals[grp] += pct

    has_fideicomiso = any(n.tipo == "fideicomiso" for n in inp.nodes)
    bc_cff: list[str] = []
    bc_pld_literal: list[str] = []
    bc_pld_conservadora: list[str] = []
    personas_detail: list[dict[str, Any]] = []

    for nid, pct in pct_by_node.items():
        node = nodes_by_id[nid]
        grp = node.grupo_familiar.strip()
        grp_pct = group_totals[grp] if grp else Decimal("0")
        trust_role = has_fideicomiso and node.rol in {
            "fideicomitente", "fideicomisario", "fiduciario", "control_contingente"
        }

        is_cff = pct > Decimal("15") or node.control_efectivo or trust_role
        is_pld_lit = pct > Decimal("25") or node.control_efectivo
        is_pld_cons = (
            is_pld_lit
            or pct >= Decimal("25")
            or grp_pct > Decimal("25")
            or trust_role
        )

        if is_cff:
            bc_cff.append(node.nombre)
        if is_pld_lit:
            bc_pld_literal.append(node.nombre)
        if is_pld_cons:
            bc_pld_conservadora.append(node.nombre)

        personas_detail.append({
            "id": nid,
            "nombre": node.nombre,
            "pct_efectivo": float(pct.quantize(_Q2)),
            "grupo_familiar": grp or None,
            "grupo_pct": float(grp_pct.quantize(_Q2)) if grp else None,
            "bc_cff": is_cff,
            "bc_pld_literal": is_pld_lit,
            "bc_pld_conservadora": is_pld_cons,
        })

    # Partes del fideicomiso (personas morales/fiduciarias) se reportan por separado en `partes_fideicomiso`,
    # mientras `bc_cff` agrupa a las personas fisicas beneficiarias controladoras finales.
    partes_fideicomiso: list[str] = []
    if has_fideicomiso:
        for n in inp.nodes:
            if n.rol in {"fideicomitente", "fideicomisario", "fiduciario", "control_contingente"}:
                partes_fideicomiso.append(f"{n.nombre} ({n.rol})")
                if n.tipo == "persona_fisica" and n.id not in pct_by_node:
                    bc_cff.append(n.nombre)

    bc_pld_active = bc_pld_conservadora if inp.stance == "conservadora" else bc_pld_literal
    has_tie_25 = any(pct == Decimal("25") for pct in pct_by_node.values())
    divergent = (set(bc_pld_conservadora) != set(bc_pld_literal)) or (
        set(bc_cff) != set(bc_pld_literal)
    )
    multi_jur = len({j.split("-")[0] for j in jurisdicciones if j}) > 1

    forks: list[InterpretiveFork] = []
    if has_tie_25 or divergent:
        forks.append(
            InterpretiveFork(
                id="C-01",
                tema="Empate 25.00% / Divergencia umbral BC (LFPIORPI >25% vs CFF >15%)",
                postura_activa=inp.stance,
                alternativa=(
                    "Postura literal: solo >25% individual es BC automatico (escalar a control por asamblea)."
                    if inp.stance == "conservadora"
                    else "Postura conservadora: sumar grupo familiar (>=25%) y aplicar umbral CFF (>15%)."
                ),
                impacto=f"bc_cff={len(bc_cff)}, bc_pld_literal={len(bc_pld_literal)}, bc_pld_conservadora={len(bc_pld_conservadora)}",
            )
        )

    funds = [
        Fundamento(doc="lfpiorpi", art="3 fracc. III inc. b", dof="16-07-2025", corpus_ref="lfpiorpi:3"),
        Fundamento(doc="cff", art="32-B Quater", dof="09-04-2026", corpus_ref="cff:32-B_Quater"),
    ]

    needs_review = bool(forks or has_fideicomiso or multi_jur)
    if needs_review:
        code = "BC_FORK_REQUIERE_REVISION"
        ok, sev = False, "WARN"
        acts = [
            "Validar cadena societaria y recabar identificacion de Beneficiarios Controladores conforme a la postura seleccionada.",
        ]
        if has_fideicomiso or multi_jur:
            acts.append(
                "Estructura con fideicomiso o jurisdicciones extranjeras: documentar partes en terminos del Art. 32-B Quater CFF y Art. 10 Sexies RCG."
            )
    else:
        code = "ALLOWED"
        ok, sev = True, "INFO"
        acts = ["Beneficiario Controlador identificado directamente sin divergencias interpretativas."]

    return Dictamen(
        ok=ok,
        code=code,
        sev=sev,
        fund=funds,
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc={
            "stance": inp.stance,
            "has_fideicomiso": has_fideicomiso,
            "partes_fideicomiso": partes_fideicomiso,
            "jurisdicciones_cadena": sorted(jurisdicciones),
            "bc_pld": bc_pld_active,
            "bc_cff": bc_cff,
            "personas_fisicas": personas_detail,
        },
        forks=forks,
    )
