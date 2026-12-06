"""Evaluadores locales deterministas para NOM-247-SE-2021/LFPC y LFPDPPP."""

from __future__ import annotations

import hashlib
import json

from lex_core.models import Dictamen, Fundamento, Nom247Input, PrivacidadInput, Rulepack
from lex_core.rulepack import assert_vigente

_F_NOM247 = Fundamento(
    doc="nom_247_se_2021", art="5.1", dof="22-03-2022", corpus_ref="nom_247_se_2021:5.1"
)
_F_LFPC_73 = Fundamento(doc="lfpc", art="73", dof="12-12-2025", corpus_ref="lfpc:73")
_F_LFPC_73_BIS = Fundamento(
    doc="lfpc", art="73 BIS", dof="12-12-2025", corpus_ref="lfpc:73_Bis"
)
_F_LFPC_56 = Fundamento(doc="lfpc", art="56", dof="12-12-2025", corpus_ref="lfpc:56")
_F_LFPDPPP_7 = Fundamento(
    doc="lfpdppp", art="7", dof="14-11-2025", corpus_ref="lfpdppp:7"
)
_F_LFPDPPP_15 = Fundamento(
    doc="lfpdppp", art="15", dof="14-11-2025", corpus_ref="lfpdppp:15"
)


def _dedup_fund(items: list[Fundamento]) -> list[Fundamento]:
    seen: set[tuple[str, str]] = set()
    out: list[Fundamento] = []
    for item in items:
        k = (item.doc, item.art)
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


def check_nom247(inp: Nom247Input, rp: Rulepack) -> Dictamen:
    """Valida requisitos NOM-247/LFPC y genera manifiesto de evidencia SHA-256."""
    assert_vigente(rp, inp.fecha)

    blocks: list[str] = []
    warns: list[str] = []
    funds: list[Fundamento] = []
    acts: list[str] = []

    if not inp.folio_rpca.strip():
        blocks.append("folio_rpca")
        funds.extend([_F_LFPC_73, _F_NOM247])
        acts.append("Registrar contrato de adhesion ante PROFECO (RPCA) antes de publicar o apartar.")

    if not inp.incluye_desglose_costos:
        blocks.append("incluye_desglose_costos")
        funds.append(_F_LFPC_73_BIS)
        acts.append("Incluir desglose de gastos de escrituracion, impuestos, avaluo y costos accesorios.")

    if inp.es_preventa and not inp.licencia_construccion_vigente:
        blocks.append("licencia_construccion_vigente")
        funds.append(_F_LFPC_73_BIS)
        acts.append("Exhibir licencias y permisos de construccion vigentes para preventa.")

    if not inp.clausula_retracto_5d:
        warns.append("clausula_retracto_5d")
        funds.append(_F_LFPC_56)
        acts.append("Incorporar derecho de revocacion de 5 dias habiles (Art. 56 LFPC).")

    if not inp.carta_derechos_entregada:
        warns.append("carta_derechos_entregada")
        funds.append(_F_NOM247)
        acts.append("Entregar Carta de Derechos del Consumidor conforme a NOM-247-SE-2021.")

    if not inp.aviso_privacidad_entregado:
        warns.append("aviso_privacidad_entregado")
        funds.append(_F_LFPDPPP_15)
        acts.append("Poner a disposicion el Aviso de Privacidad previo al apartado.")

    manifest = {
        "fecha": inp.fecha.isoformat(),
        "inmueble_ref": inp.inmueble_ref,
        "precio_total_mxn": str(inp.precio_total_mxn),
        "m2_construccion": str(inp.m2_construccion),
        "es_preventa": inp.es_preventa,
        "folio_rpca": inp.folio_rpca,
        "acabados_declarados": inp.acabados_declarados,
    }
    canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    evidence_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    if blocks:
        ok, sev, code = False, "BLOCK", "NOM247_BLOQUEO_PUBLICACION"
    elif warns:
        ok, sev, code = False, "WARN", "NOM247_INCOMPLETO"
    else:
        ok, sev, code = True, "INFO", "ALLOWED"
        funds = [_F_NOM247, _F_LFPC_73]
        acts.append("Publicacion/apartado cumple requisitos NOM-247-SE-2021 y LFPC.")

    return Dictamen(
        ok=ok,
        code=code,
        sev=sev,
        fund=_dedup_fund(funds),
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc={
            "missing": blocks + warns,
            "evidence_sha256": evidence_sha256,
            "evidence_manifest": manifest,
        },
    )


def check_privacidad(inp: PrivacidadInput, rp: Rulepack) -> Dictamen:
    """Valida cumplimiento LFPDPPP / RLFPDPPP en recoleccion de KYC inmobiliario."""
    assert_vigente(rp, inp.fecha)

    blocks: list[str] = []
    warns: list[str] = []
    funds: list[Fundamento] = []
    acts: list[str] = []

    if not inp.aviso_privacidad_previo:
        blocks.append("aviso_privacidad_previo")
        funds.append(_F_LFPDPPP_15)
        acts.append("Exhibir aviso de privacidad integral previo a recabar datos del titular.")

    if inp.recaba_datos_patrimoniales_kyc and not inp.consentimiento_expreso_patrimonial:
        blocks.append("consentimiento_expreso_patrimonial")
        funds.append(_F_LFPDPPP_7)
        acts.append("Recabar consentimiento expreso para datos financieros o patrimoniales (Art. 7 LFPDPPP).")

    if inp.retencion_pii_en_nube_terceros:
        warns.append("retencion_pii_en_nube_terceros")
        funds.append(_F_LFPDPPP_15)
        acts.append("Evitar retencion de PII en capas de terceros; mantener boveda aislada por responsable.")

    if not inp.mecanismo_arco_activo:
        warns.append("mecanismo_arco_activo")
        funds.append(_F_LFPDPPP_15)
        acts.append("Habilitar mecanismo y procedimiento claro para ejercer derechos ARCO.")

    if not inp.clausula_transferencias_autoridad_notario:
        warns.append("clausula_transferencias_autoridad_notario")
        funds.append(_F_LFPDPPP_15)
        acts.append("Informar transferencias necesarias hacia notario publico, UIF/SAT y autoridades.")

    if not inp.revision_humana_decision_automatizada:
        warns.append("revision_humana_decision_automatizada")
        funds.append(_F_LFPDPPP_15)
        acts.append("Garantizar derecho de reconsideracion humana frente a decisiones automatizadas.")

    if blocks:
        ok, sev, code = False, "BLOCK", "PRIVACIDAD_BLOQUEO_CONSENTIMIENTO"
    elif warns:
        ok, sev, code = False, "WARN", "PRIVACIDAD_BRECHAS_AVISO"
    else:
        ok, sev, code = True, "INFO", "ALLOWED"
        funds = [_F_LFPDPPP_7, _F_LFPDPPP_15]
        acts.append("Flujo de datos personales cumple aviso, consentimiento expreso y derechos ARCO.")

    return Dictamen(
        ok=ok,
        code=code,
        sev=sev,
        fund=_dedup_fund(funds),
        act=acts,
        rp=rp.version,
        hso=True,
        disclaimer=rp.disclaimer,
        calc={"gaps": blocks + warns},
    )
