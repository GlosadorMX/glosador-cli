"""Modelos Pydantic v2 para entradas, rulepacks, corpus, screening, BC y dictamenes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

MedioPago = Literal["transferencia", "cheque", "tarjeta", "efectivo"]
TipoActividadPld = Literal["compraventa_desarrollo", "recepcion_recursos_desarrollo"]
PolicyStance = Literal["conservadora", "literal"]


class Fundamento(BaseModel):
    """Referencia normativa verificable."""

    doc: str
    art: str
    dof: str
    corpus_ref: str | None = None


class InterpretiveFork(BaseModel):
    """Zona gris en DACGs/RCG con postura activa y lectura alternativa."""

    id: str
    tema: str
    postura_activa: PolicyStance
    alternativa: str
    impacto: str


class CorpusEntry(BaseModel):
    """Articulo o publicacion congelada dentro del Rulepack vertical."""

    ref: str
    doc: str
    art: str
    dof: str
    url: str
    sha256: str
    txt: str


class RulepackPld(BaseModel):
    """Parametros y fundamentos PLD/FT para inmuebles."""

    umbral_aviso_uma: int = Field(gt=0)
    ventana_acumulacion_meses: int = Field(gt=0)
    tope_efectivo_inmuebles_uma: int = Field(gt=0)
    fund_aviso_v: Fundamento
    fund_aviso_v_bis: Fundamento
    fund_acumulacion: Fundamento
    fund_efectivo: Fundamento


class RulepackFiscal(BaseModel):
    """Parametros y fundamentos fiscales (IVA y LISR efectivo)."""

    tasa_iva_general: Decimal = Field(gt=0)
    efectivo_deducibilidad_mxn: Decimal = Field(gt=0)
    efectivo_informativa_mxn: Decimal = Field(gt=0)
    fund_iva_general: Fundamento
    fund_iva_suelo_exento: Fundamento
    fund_iva_casa_habitacion: Fundamento
    fund_efectivo_2k: Fundamento
    fund_efectivo_100k: Fundamento


class Rulepack(BaseModel):
    """Bundle versionado bitemporal de reglas deterministas."""

    version: str
    vigencia_inicio: date
    vigencia_fin: date
    uma_mxn: Decimal = Field(gt=0)
    uma_fund: Fundamento
    pld: RulepackPld
    fiscal: RulepackFiscal
    disclaimer: str


class TxPrevio(BaseModel):
    """Operacion previa dentro de la ventana movil."""

    fecha: date
    monto_mxn: Decimal = Field(gt=0)
    medio_pago: MedioPago = "transferencia"


class TxInput(BaseModel):
    """Entrada para evaluar operacion o apartado inmobiliario (sin PII)."""

    fecha: date
    monto_mxn: Decimal = Field(gt=0)
    medio_pago: MedioPago = "transferencia"
    tipo_actividad: TipoActividadPld = "compraventa_desarrollo"
    historial: list[TxPrevio] = Field(default_factory=list)


class FiscalInput(BaseModel):
    """Entrada para prorrateo de IVA inmobiliario y escalones de efectivo LISR."""

    fecha: date
    valor_terreno_mxn: Decimal = Field(default=Decimal("0"), ge=0)
    valor_construccion_habitacional_mxn: Decimal = Field(default=Decimal("0"), ge=0)
    valor_construccion_comercial_mxn: Decimal = Field(default=Decimal("0"), ge=0)
    monto_efectivo_mxn: Decimal = Field(default=Decimal("0"), ge=0)
    es_condo_hotel: bool = False
    stance: PolicyStance = "conservadora"

    @model_validator(mode="after")
    def _validate_positive_total(self) -> FiscalInput:
        total = (
            self.valor_terreno_mxn
            + self.valor_construccion_habitacional_mxn
            + self.valor_construccion_comercial_mxn
        )
        if total <= 0:
            raise ValueError(
                "La suma de terreno, construccion habitacional y comercial debe ser > 0"
            )
        return self


class ScreenTarget(BaseModel):
    """Entidad y vinculados a cruzar localmente contra listas publicas."""

    id: str = "TARGET-1"
    nombre: str
    rfc: str = ""
    aliases: list[str] = Field(default_factory=list)
    jurisdicciones: list[str] = Field(default_factory=list)
    entidades_vinculadas: list[dict[str, Any]] = Field(default_factory=list)


class WatchlistMatch(BaseModel):
    """Coincidencia detectada por el motor KYC (exacta o fuzzy)."""

    lista: str
    match_type: Literal["rfc_exact", "name_exact", "name_fuzzy", "jurisdiction"]
    score: float
    query_value: str
    matched_name: str
    matched_rfc: str = ""
    estatus: str
    oficio_dof: str
    rol: str = "titular"
    fund_ref: str = ""


class BcNode(BaseModel):
    """Nodo del grafo societario o de fideicomiso."""

    id: str
    nombre: str
    tipo: Literal["persona_fisica", "persona_moral", "fideicomiso", "aenp"]
    jurisdiccion: str = "MX"
    rol: str = ""
    control_efectivo: bool = False
    grupo_familiar: str = ""


class BcEdge(BaseModel):
    """Arista de participacion porcentual directa (parent_id posee/controla a child_id)."""

    parent_id: str
    child_id: str
    pct: Decimal = Field(ge=0, le=100)


class BcInput(BaseModel):
    """Grafo societario para resolucion de Beneficiario Controlador (CFF vs LFPIORPI)."""

    fecha: date
    root_id: str
    nodes: list[BcNode]
    edges: list[BcEdge] = Field(default_factory=list)
    stance: PolicyStance = "conservadora"


class Nom247Input(BaseModel):
    """Entrada para pre-publicacion inmobiliaria NOM-247-SE-2021 y LFPC."""

    fecha: date
    inmueble_ref: str
    precio_total_mxn: Decimal = Field(gt=0)
    m2_construccion: Decimal = Field(gt=0)
    es_preventa: bool = False
    folio_rpca: str = ""
    incluye_desglose_costos: bool = False
    licencia_construccion_vigente: bool = False
    carta_derechos_entregada: bool = False
    aviso_privacidad_entregado: bool = False
    clausula_retracto_5d: bool = False
    acabados_declarados: str = ""


class PrivacidadInput(BaseModel):
    """Entrada para validacion LFPDPPP / RLFPDPPP sin envio de PII."""

    fecha: date
    aviso_privacidad_previo: bool = False
    recaba_datos_patrimoniales_kyc: bool = True
    consentimiento_expreso_patrimonial: bool = False
    clausula_transferencias_autoridad_notario: bool = False
    mecanismo_arco_activo: bool = False
    revision_humana_decision_automatizada: bool = False
    retencion_pii_en_nube_terceros: bool = False


class Dictamen(BaseModel):
    """Contrato de salida compacto para agentes e integraciones."""

    ok: bool
    code: str
    sev: Literal["INFO", "WARN", "BLOCK"]
    fund: list[Fundamento]
    act: list[str]
    rp: str = Field(description="rulepack_version")
    hso: Literal[True] = Field(default=True, description="requires_human_signoff")
    disclaimer: str
    calc: dict[str, Any] = Field(default_factory=dict)
    forks: list[InterpretiveFork] = Field(default_factory=list)
