"""Adaptadores deterministas de payloads CRM (HubSpot, Salesforce, Pipedrive, CSV, JSON plano) a formato canonico."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    CDMX_TZ = ZoneInfo("America/Mexico_City")
except ZoneInfoNotFoundError:
    # Mexico City abolió el horario de verano (DOF 28-10-2022); UTC-06 fijo todo el año.
    CDMX_TZ = timezone(timedelta(hours=-6))

CRM_FORMATS: tuple[str, ...] = (
    "auto",
    "native",
    "custom",
    "flat-json",
    "csv",
    "hubspot",
    "salesforce",
    "pipedrive",
)

ROLE_DEFAULT_ACTIVITY: dict[str, str] = {
    "desarrollador": "recepcion_recursos_desarrollo",
    "comercializador": "compraventa_desarrollo",
    "broker": "compraventa_desarrollo",
    "notaria": "compraventa_desarrollo",
}

_PAYMENT_MAP: dict[str, str] = {
    "transferencia": "transferencia",
    "transfer": "transferencia",
    "wire": "transferencia",
    "spei": "transferencia",
    "bank_transfer": "transferencia",
    "cheque": "cheque",
    "check": "cheque",
    "tarjeta": "tarjeta",
    "card": "tarjeta",
    "credit_card": "tarjeta",
    "debit_card": "tarjeta",
    "efectivo": "efectivo",
    "cash": "efectivo",
}


def _norm_date(value: Any, *, allow_today_default: bool = False) -> str:
    raw = str(value or "").strip()
    if not raw:
        if allow_today_default:
            return datetime.now(CDMX_TZ).date().isoformat()
        raise ValueError("Falta campo de fecha (fecha/closedate/CloseDate).")
    return raw[:10]


def _norm_payment(value: Any) -> str:
    cleaned = str(value or "transferencia").strip().casefold().replace(" ", "_")
    return _PAYMENT_MAP.get(cleaned, cleaned or "transferencia")


def _norm_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or str(value).strip() == "":
        return default
    low = str(value).strip().casefold()
    if low in {"1", "true", "t", "si", "sí", "yes", "y"}:
        return True
    if low in {"0", "false", "f", "no", "n"}:
        return False
    return default


def _norm_float(value: Any) -> float:
    cleaned = str(value).replace(",", "").replace("$", "").strip()
    return float(cleaned)


def _norm_activity(value: Any, default_activity: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return default_activity
    low = raw.casefold()
    if low in {"recepcion_recursos_desarrollo", "recepcion", "desarrollo", "preventa_desarrollo"}:
        return "recepcion_recursos_desarrollo"
    if low in {"compraventa_desarrollo", "compraventa", "venta", "inmueble"}:
        return "compraventa_desarrollo"
    return raw


def _maybe_fiscal_input(row: dict[str, Any], fecha: str) -> dict[str, Any] | None:
    if isinstance(row.get("fiscal_input"), dict):
        return dict(row["fiscal_input"])
    has_fiscal_cols = any(
        row.get(k) not in (None, "")
        for k in (
            "valor_terreno_mxn",
            "valor_construccion_habitacional_mxn",
            "valor_construccion_comercial_mxn",
        )
    )
    if not has_fiscal_cols:
        return None
    return {
        "fecha": fecha,
        "valor_terreno_mxn": _norm_float(row.get("valor_terreno_mxn") or 0),
        "valor_construccion_habitacional_mxn": _norm_float(
            row.get("valor_construccion_habitacional_mxn") or 0
        ),
        "valor_construccion_comercial_mxn": _norm_float(
            row.get("valor_construccion_comercial_mxn") or 0
        ),
        "monto_efectivo_mxn": _norm_float(row.get("monto_efectivo_mxn") or 0),
        "es_condo_hotel": _norm_bool(row.get("es_condo_hotel"), default=False),
    }


def _maybe_nom247_input(row: dict[str, Any], fecha: str, cid: str, monto_mxn: float) -> dict[str, Any] | None:
    if isinstance(row.get("nom247_input"), dict):
        return dict(row["nom247_input"])
    nom_keys = (
        "es_preventa",
        "folio_rpca",
        "retracto_5d_aceptado",
        "clausula_retracto_5d",
        "carta_derechos_entregada",
        "desglose_costos_mostrado",
        "incluye_desglose_costos",
        "licencia_construccion_vigente",
    )
    if not any(row.get(k) not in (None, "") for k in nom_keys):
        return None
    inmueble = str(
        row.get("inmueble_ref")
        or row.get("unidad_id")
        or row.get("unidad")
        or row.get("proyecto")
        or cid
    ).strip()
    raw_precio = row.get("precio_total_mxn")
    precio = _norm_float(raw_precio) if raw_precio not in (None, "") else max(monto_mxn, 1.0)
    raw_m2 = row.get("m2_construccion")
    m2 = _norm_float(raw_m2) if raw_m2 not in (None, "") else 1.0
    aviso_raw = (
        row.get("aviso_privacidad_entregado")
        if row.get("aviso_privacidad_entregado") not in (None, "")
        else row.get("aviso_privacidad_aceptado", row.get("aviso_privacidad_previo"))
    )
    retracto_raw = (
        row.get("clausula_retracto_5d")
        if row.get("clausula_retracto_5d") not in (None, "")
        else row.get("retracto_5d_aceptado")
    )
    desglose_raw = (
        row.get("incluye_desglose_costos")
        if row.get("incluye_desglose_costos") not in (None, "")
        else row.get("desglose_costos_mostrado")
    )
    return {
        "fecha": fecha,
        "inmueble_ref": inmueble,
        "precio_total_mxn": precio,
        "m2_construccion": m2,
        "es_preventa": _norm_bool(row.get("es_preventa"), default=True),
        "folio_rpca": str(row.get("folio_rpca") or "").strip(),
        "clausula_retracto_5d": _norm_bool(retracto_raw, default=True),
        "carta_derechos_entregada": _norm_bool(row.get("carta_derechos_entregada"), default=True),
        "aviso_privacidad_entregado": _norm_bool(aviso_raw, default=True),
        "incluye_desglose_costos": _norm_bool(desglose_raw, default=True),
        "licencia_construccion_vigente": _norm_bool(row.get("licencia_construccion_vigente"), default=True),
    }


def _maybe_privacidad_input(row: dict[str, Any], fecha: str) -> dict[str, Any] | None:
    if isinstance(row.get("privacidad_input"), dict):
        return dict(row["privacidad_input"])
    priv_keys = (
        "aviso_privacidad_aceptado",
        "aviso_privacidad_previo",
        "consentimiento_patrimonial",
        "consentimiento_expreso_patrimonial",
        "mecanismo_arco_activo",
        "transferencias_notario_aceptadas",
        "clausula_transferencias_autoridad_notario",
    )
    if not any(row.get(k) not in (None, "") for k in priv_keys):
        return None
    aviso_raw = (
        row.get("aviso_privacidad_previo")
        if row.get("aviso_privacidad_previo") not in (None, "")
        else row.get("aviso_privacidad_aceptado")
    )
    cons_raw = (
        row.get("consentimiento_expreso_patrimonial")
        if row.get("consentimiento_expreso_patrimonial") not in (None, "")
        else row.get("consentimiento_patrimonial")
    )
    transf_raw = (
        row.get("clausula_transferencias_autoridad_notario")
        if row.get("clausula_transferencias_autoridad_notario") not in (None, "")
        else row.get("transferencias_notario_aceptadas")
    )
    return {
        "fecha": fecha,
        "aviso_privacidad_previo": _norm_bool(aviso_raw, default=False),
        "recaba_datos_patrimoniales_kyc": _norm_bool(row.get("recaba_datos_patrimoniales_kyc"), default=True),
        "consentimiento_expreso_patrimonial": _norm_bool(cons_raw, default=True),
        "clausula_transferencias_autoridad_notario": _norm_bool(transf_raw, default=True),
        "mecanismo_arco_activo": _norm_bool(row.get("mecanismo_arco_activo"), default=True),
        "retencion_pii_en_nube_terceros": _norm_bool(row.get("retencion_pii_en_nube_terceros"), default=False),
        "revision_humana_decision_automatizada": _norm_bool(
            row.get("revision_humana_decision_automatizada"), default=True
        ),
    }


def _flat_record_to_cliente(
    row: dict[str, Any], idx: int, *, default_activity: str, allow_today_default: bool = False
) -> dict[str, Any]:
    cid = str(
        row.get("id")
        or row.get("apartado_id")
        or row.get("unidad_id")
        or row.get("external_id")
        or row.get("deal_id")
        or row.get("cliente_id")
        or row.get("folio")
        or f"CRM-{idx + 1}"
    ).strip()
    nombre = str(
        row.get("nombre_rimbombante")
        or row.get("comprador")
        or row.get("prospecto")
        or row.get("nombre")
        or row.get("name")
        or row.get("razon_social")
        or row.get("cliente")
        or f"Prospecto {cid}"
    ).strip()
    rfc = str(row.get("rfc_ficticio") or row.get("rfc") or "").strip()
    jur = str(
        row.get("jurisdiccion_constitucion")
        or row.get("jurisdiccion")
        or row.get("entidad")
        or "MX"
    ).strip()
    fecha = _norm_date(
        row.get("fecha") or row.get("operation_date") or row.get("closedate"),
        allow_today_default=allow_today_default,
    )
    raw_monto = row.get("monto_mxn")
    for alt_key in ("monto_apartado_mxn", "apartado_mxn", "monto", "amount"):
        if raw_monto in (None, "") and row.get(alt_key) not in (None, ""):
            raw_monto = row.get(alt_key)
    if raw_monto in (None, ""):
        raise ValueError(f"Registro {cid}: falta monto_mxn / monto_apartado_mxn.")
    monto_mxn = _norm_float(raw_monto)

    historial_raw = row.get("historial")
    historial = historial_raw if isinstance(historial_raw, list) else []

    out: dict[str, Any] = {
        "id": cid,
        "nombre_rimbombante": nombre,
        "rfc_ficticio": rfc,
        "jurisdiccion_constitucion": jur,
        "tx_input": {
            "fecha": fecha,
            "monto_mxn": monto_mxn,
            "medio_pago": _norm_payment(
                row.get("medio_pago") or row.get("metodo_pago") or row.get("forma_pago") or row.get("payment_method")
            ),
            "tipo_actividad": _norm_activity(row.get("tipo_actividad"), default_activity),
            "historial": historial,
        },
    }
    if isinstance(row.get("estructura_societaria"), dict):
        out["estructura_societaria"] = row["estructura_societaria"]
    fiscal = _maybe_fiscal_input(row, fecha)
    if fiscal is not None:
        out["fiscal_input"] = fiscal
    if isinstance(row.get("bc_graph"), dict):
        out["bc_graph"] = row["bc_graph"]
    nom247 = _maybe_nom247_input(row, fecha, cid, monto_mxn)
    if nom247 is not None:
        out["nom247_input"] = nom247
    privacidad = _maybe_privacidad_input(row, fecha)
    if privacidad is not None:
        out["privacidad_input"] = privacidad
    return out


def _hubspot_to_clientes(data: Any, *, default_activity: str) -> list[dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        items = data["results"]
    elif isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("Payload HubSpot invalido.")

    clientes: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Elemento HubSpot #{idx} debe ser objeto.")
        props = item.get("properties") if isinstance(item.get("properties"), dict) else item
        flat = dict(props)
        flat.setdefault("id", item.get("id") or props.get("hs_object_id") or f"HS-{idx + 1}")
        flat.setdefault(
            "nombre",
            props.get("contact_name")
            or props.get("company_name")
            or props.get("dealname")
            or props.get("firstname"),
        )
        flat.setdefault("rfc", props.get("rfc") or props.get("rfc_cliente") or "")
        flat.setdefault("fecha", props.get("closedate") or props.get("createdate") or props.get("fecha"))
        flat.setdefault("monto_mxn", props.get("amount") if props.get("amount") not in (None, "") else props.get("monto_mxn"))
        flat.setdefault("medio_pago", props.get("payment_method") or props.get("medio_pago"))
        flat.setdefault("tipo_actividad", props.get("tipo_actividad") or props.get("activity_type"))
        flat.setdefault("jurisdiccion", props.get("jurisdiccion") or props.get("country") or "MX")
        for extra in ("fiscal_input", "bc_graph", "nom247_input", "privacidad_input", "historial", "estructura_societaria"):
            if extra in item and extra not in flat:
                flat[extra] = item[extra]
        clientes.append(_flat_record_to_cliente(flat, idx, default_activity=default_activity))
    return clientes


def _salesforce_to_clientes(data: Any, *, default_activity: str) -> list[dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("records"), list):
        items = data["records"]
    elif isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = [data]
    else:
        raise ValueError("Payload Salesforce invalido.")

    clientes: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Registro Salesforce #{idx} debe ser objeto.")
        acct = item.get("Account") if isinstance(item.get("Account"), dict) else {}
        flat = dict(item)
        flat.setdefault("id", item.get("Id") or item.get("id") or f"SF-{idx + 1}")
        flat.setdefault("nombre", acct.get("Name") or item.get("Name") or item.get("nombre"))
        flat.setdefault("rfc", acct.get("RFC__c") or item.get("RFC__c") or item.get("rfc") or "")
        flat.setdefault("fecha", item.get("CloseDate") or item.get("fecha"))
        flat.setdefault("monto_mxn", item.get("Amount") if item.get("Amount") not in (None, "") else item.get("monto_mxn"))
        flat.setdefault("medio_pago", item.get("Payment_Method__c") or item.get("medio_pago"))
        flat.setdefault("tipo_actividad", item.get("Activity_Type__c") or item.get("tipo_actividad"))
        flat.setdefault("jurisdiccion", acct.get("BillingCountry") or item.get("jurisdiccion") or "MX")
        clientes.append(_flat_record_to_cliente(flat, idx, default_activity=default_activity))
    return clientes


def _pipedrive_to_clientes(data: Any, *, default_activity: str) -> list[dict[str, Any]]:
    inner = data.get("data") if isinstance(data, dict) and "data" in data else data
    if isinstance(inner, list):
        items = inner
    elif isinstance(inner, dict):
        items = [inner]
    else:
        raise ValueError("Payload Pipedrive invalido.")

    clientes: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Deal Pipedrive #{idx} debe ser objeto.")
        flat = dict(item)
        flat.setdefault("id", item.get("id") or f"PD-{idx + 1}")
        flat.setdefault("nombre", item.get("person_name") or item.get("org_name") or item.get("title"))
        flat.setdefault("rfc", item.get("rfc") or "")
        flat.setdefault("fecha", item.get("expected_close_date") or item.get("add_time") or item.get("fecha"))
        flat.setdefault("monto_mxn", item.get("value") if item.get("value") not in (None, "") else item.get("monto_mxn"))
        flat.setdefault("medio_pago", item.get("payment_method") or item.get("medio_pago"))
        clientes.append(_flat_record_to_cliente(flat, idx, default_activity=default_activity))
    return clientes


def _detect_json_format(data: Any) -> str:
    if isinstance(data, dict):
        if isinstance(data.get("clientes"), list):
            return "native"
        if isinstance(data.get("results"), list) or isinstance(data.get("properties"), dict):
            return "hubspot"
        if isinstance(data.get("records"), list) or "CloseDate" in data or "Amount" in data:
            return "salesforce"
        if "data" in data and isinstance(data["data"], (dict, list)):
            sample = data["data"][0] if isinstance(data["data"], list) and data["data"] else data["data"]
            if isinstance(sample, dict) and ("value" in sample or "person_name" in sample or "org_name" in sample):
                return "pipedrive"
    if isinstance(data, list) and data and isinstance(data[0], dict):
        first = data[0]
        if isinstance(first.get("properties"), dict):
            return "hubspot"
        if "Amount" in first or "CloseDate" in first or "Id" in first:
            return "salesforce"
    return "flat-json"


def normalize_crm_payload(
    raw: str | dict[str, Any] | list[Any],
    *,
    crm_format: str = "auto",
    default_activity: str = "compraventa_desarrollo",
) -> tuple[dict[str, Any], str]:
    """Convierte CSV o JSON (nativo, HubSpot, Salesforce, Pipedrive, plano) a lote canonico ``clientes[]``."""
    fmt = crm_format.strip().casefold()
    if fmt not in CRM_FORMATS:
        raise ValueError(f"Formato CRM no soportado '{crm_format}'. Usa: {', '.join(CRM_FORMATS)}.")

    parsed: Any = raw
    if isinstance(raw, str):
        stripped = raw.lstrip("\ufeff \t\r\n")
        if not stripped:
            raise ValueError("Entrada CRM vacia.")
        if fmt == "csv" or (fmt == "auto" and not stripped.startswith(("{", "["))):
            reader = csv.DictReader(io.StringIO(stripped))
            if not reader.fieldnames:
                raise ValueError("CSV CRM sin encabezados.")
            rows = [dict(r) for r in reader if any(str(v or "").strip() for v in r.values())]
            if not rows:
                raise ValueError("CSV CRM sin registros.")
            return (
                {"clientes": [_flat_record_to_cliente(r, i, default_activity=default_activity) for i, r in enumerate(rows)]},
                "csv",
            )
        parsed = json.loads(stripped)

    resolved = _detect_json_format(parsed) if fmt == "auto" else fmt
    if resolved == "native":
        if not isinstance(parsed, dict) or not isinstance(parsed.get("clientes"), list):
            raise ValueError("El formato nativo requiere un objeto con arreglo 'clientes'.")
        return parsed, "native"
    if resolved == "hubspot":
        return {"clientes": _hubspot_to_clientes(parsed, default_activity=default_activity)}, "hubspot"
    if resolved == "salesforce":
        return {"clientes": _salesforce_to_clientes(parsed, default_activity=default_activity)}, "salesforce"
    if resolved == "pipedrive":
        return {"clientes": _pipedrive_to_clientes(parsed, default_activity=default_activity)}, "pipedrive"
    if resolved in {"flat-json", "custom"}:
        rows = parsed if isinstance(parsed, list) else [parsed]
        if not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"{resolved} requiere un objeto o lista de objetos JSON.")
        return (
            {
                "clientes": [
                    _flat_record_to_cliente(
                        r,
                        i,
                        default_activity=default_activity,
                        allow_today_default=(resolved == "custom" or any(
                            k in r for k in ("monto_apartado_mxn", "apartado_mxn", "comprador", "unidad_id", "apartado_id")
                        )),
                    )
                    for i, r in enumerate(rows)
                ]
            },
            resolved,
        )
    raise ValueError(f"Formato CRM no soportado '{crm_format}'.")
