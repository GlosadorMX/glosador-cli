"""Adaptadores deterministas de payloads CRM (HubSpot, Salesforce, Pipedrive, CSV, JSON plano) a formato canonico."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

CRM_FORMATS: tuple[str, ...] = (
    "auto",
    "native",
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


def _norm_date(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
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


def _flat_record_to_cliente(
    row: dict[str, Any], idx: int, *, default_activity: str
) -> dict[str, Any]:
    cid = str(
        row.get("id")
        or row.get("external_id")
        or row.get("deal_id")
        or row.get("cliente_id")
        or f"CRM-{idx + 1}"
    ).strip()
    nombre = str(
        row.get("nombre_rimbombante")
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
    fecha = _norm_date(row.get("fecha") or row.get("operation_date") or row.get("closedate"))
    raw_monto = row.get("monto_mxn")
    if raw_monto in (None, ""):
        raw_monto = row.get("monto") if row.get("monto") not in (None, "") else row.get("amount")
    if raw_monto in (None, ""):
        raise ValueError(f"Registro {cid}: falta monto_mxn.")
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
            "medio_pago": _norm_payment(row.get("medio_pago") or row.get("payment_method")),
            "tipo_actividad": _norm_activity(row.get("tipo_actividad"), default_activity),
            "historial": historial,
        },
    }
    if isinstance(row.get("estructura_societaria"), dict):
        out["estructura_societaria"] = row["estructura_societaria"]
    fiscal = _maybe_fiscal_input(row, fecha)
    if fiscal is not None:
        out["fiscal_input"] = fiscal
    for passthrough in ("bc_graph", "nom247_input", "privacidad_input"):
        if isinstance(row.get(passthrough), dict):
            out[passthrough] = row[passthrough]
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
    if resolved == "flat-json":
        rows = parsed if isinstance(parsed, list) else [parsed]
        if not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError("flat-json requiere un objeto o lista de objetos JSON.")
        return {
            "clientes": [_flat_record_to_cliente(r, i, default_activity=default_activity) for i, r in enumerate(rows)]
        }, "flat-json"
    raise ValueError(f"Formato CRM no soportado '{crm_format}'.")
