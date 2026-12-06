"""Contrato de salida, recorte por campos/limite y exit codes para agentes."""

from __future__ import annotations

import json
import sys
from enum import IntEnum
from pathlib import Path
from typing import Any, NoReturn

import typer


class ExitCode(IntEnum):
    OK = 0
    ALERT = 2
    INVALID_INPUT = 3
    RULEPACK_STALE = 4
    AUTH_ERROR = 5
    SOURCE_UNVERIFIABLE = 6


def ensure_utf8_stdio() -> None:
    """Evita fallos cp1252 en Windows cuando stdout/stderr no son UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def resolve_format(fmt: str | None) -> str:
    """Usa json-min por defecto cuando stdout no es TTY."""
    if fmt is None:
        return "json" if sys.stdout.isatty() else "json-min"
    if fmt not in {"json-min", "json", "text"}:
        raise ValueError(f"Formato no soportado: {fmt}. Usa json-min, json o text.")
    return fmt


def _apply_limit(payload: dict[str, Any], limit: int | None) -> dict[str, Any]:
    if limit is not None and limit > 0 and isinstance(payload.get("items"), list):
        copied = dict(payload)
        copied["items"] = copied["items"][:limit]
        return copied
    return payload


def apply_fields_and_limit(
    payload: dict[str, Any], fields: str | None, limit: int | None
) -> dict[str, Any]:
    """Aplica --limit sobre `items` y recorta llaves top-level con --fields."""
    result = _apply_limit(payload, limit)
    if fields:
        wanted = [f.strip() for f in fields.split(",") if f.strip()]
        result = {k: result[k] for k in wanted if k in result}
    return result


def _format_scalar(val: Any) -> str:
    if isinstance(val, list):
        return ", ".join(_format_scalar(x) for x in val)
    if isinstance(val, dict):
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"), default=str)
    return str(val)


def _format_item_text(idx: int, item: Any) -> list[str]:
    if not isinstance(item, dict):
        return [f"{idx}. {item}"]
    # Seccion de ley (ley estructura)
    if "titulo" in item and ("tipo" in item or "rango" in item):
        pref = f"[{item['tipo']}] " if item.get("tipo") else ""
        rango = f" ({item['rango']})" if item.get("rango") else ""
        return [f"{idx}. {pref}{item['titulo']}{rango}"]
    # Resultado batch con fallo o exito
    if "ok" in item and "consulta" in item:
        if item.get("ok"):
            header = f"{item.get('doc', '')} Art. {item.get('art', '')}".strip()
            snippet = str(item.get("txt") or "").strip().replace("\n", " ")
            if len(snippet) > 220:
                snippet = snippet[:217] + "..."
            return [f"{idx}. [OK] {header}: {snippet}"]
        return [f"{idx}. [FAIL] {_format_scalar(item.get('consulta'))}: {item.get('error', '')}"]
    # Tesis / Jurisprudencia
    if "rubro" in item:
        title = " | ".join(str(x) for x in (item.get("clave") or item.get("registro"), item.get("rubro")) if x)
        meta = [
            str(x)
            for x in (
                f"Reg. {item['registro']}" if item.get("registro") else None,
                item.get("instancia"),
                item.get("epoca"),
                item.get("fecha"),
                f"Materia: {_format_scalar(item['materia'])}" if item.get("materia") else None,
            )
            if x
        ]
        lines = [f"{idx}. {title}"]
        if meta:
            lines.append("   " + " | ".join(meta))
        if item.get("snippet"):
            lines.append(f"   {item['snippet']}")
        if item.get("url"):
            lines.append(f"   URL: {item['url']}")
        return lines
    # Ley en ley_buscar
    if "doc" in item and "nom" in item:
        meta = ", ".join(
            x
            for x in (
                str(item["vig"]) if item.get("vig") else "",
                f"DOF {item['dof']}" if item.get("dof") else "",
                f"{item['arts']} arts." if item.get("arts") is not None else "",
            )
            if x
        )
        lines = [f"{idx}. {item['doc']} | {item['nom']}" + (f" [{meta}]" if meta else "")]
        if item.get("url"):
            lines.append(f"   URL: {item['url']}")
        return lines
    # Publicacion DOF
    if "title" in item and "id" in item:
        meta = ", ".join(x for x in (str(item.get("fecha") or ""), str(item.get("tipo") or ""), str(item.get("ent") or "")) if x)
        lines = [f"{idx}. {item['title']} (id={item['id']}" + (f", {meta}" if meta else "") + ")"]
        if item.get("url"):
            lines.append(f"   URL: {item['url']}")
        return lines
    # Generico compacto (planes, carpetas, perfiles, CRM)
    parts = [f"{k}={_format_scalar(v)}" for k, v in item.items() if v is not None and v != ""]
    return [f"{idx}. " + " | ".join(parts)]


def _format_text(data: dict[str, Any]) -> str:
    if data.get("ok") is False and "err" in data:
        code = data.get("code", "ERROR")
        lines = [f"[ERROR {code}] {data['err']}"]
        if data.get("details"):
            lines.append(f"Detalles: {_format_scalar(data['details'])}")
        return "\n".join(lines) + "\n"

    if "saved" in data and "bytes" in data:
        head = f"Guardado: {data['saved']} ({data['bytes']} bytes)"
        if "code" in data:
            head += f" [{data.get('sev', '')} {data['code']}]"
        return head + "\n"

    if "sev" in data and "fund" in data:
        lines = [f"[{data['sev']}] {data.get('code', '')} (rp={data.get('rp', '')}, hso={data.get('hso', True)})".strip()]
        for f in data.get("fund") or []:
            if isinstance(f, dict):
                lines.append(f"Fundamento: {f.get('doc', '')} Art. {f.get('art', '')} (DOF {f.get('dof', '')})".strip())
        for a in data.get("act") or []:
            lines.append(f"Accion: {a}")
        for fk in data.get("forks") or []:
            if isinstance(fk, dict):
                lines.append(f"Criterio ({fk.get('tema', '')}): {fk.get('conservadora', '')} / {fk.get('literal', '')}")
        if data.get("disclaimer"):
            lines.append(f"Nota: {data['disclaimer']}")
        return "\n".join(lines) + "\n"

    if "txt" in data:
        lines: list[str] = []
        if data.get("rubro"):
            head = " | ".join(str(x) for x in (data.get("clave") or data.get("registro"), data.get("rubro")) if x)
            lines.append(head)
            meta = " | ".join(
                str(x)
                for x in (
                    f"Reg. {data['registro']}" if data.get("registro") else None,
                    data.get("instancia"),
                    data.get("epoca"),
                    data.get("fecha"),
                    f"Materia: {_format_scalar(data['materia'])}" if data.get("materia") else None,
                )
                if x
            )
            if meta:
                lines.append(meta)
        elif data.get("doc") or data.get("art"):
            head = f"{data.get('doc', '')} Art. {data.get('art', '')}".strip()
            if data.get("sub"):
                head += f" ({data['sub']})"
            if data.get("dof"):
                head += f" | DOF {data['dof']}"
            lines.append(head)
        elif data.get("title"):
            meta = " | ".join(str(x) for x in (data.get("fecha"), data.get("ent"), data.get("id")) if x)
            lines.append(f"{data['title']}" + (f" [{meta}]" if meta else ""))
        lines.append("")
        lines.append(str(data["txt"]).strip())
        if data.get("url"):
            lines.extend(["", f"URL: {data['url']}"])
        return "\n".join(lines) + "\n"

    if isinstance(data.get("items"), list):
        lines = []
        if "doc" in data and "nom" in data:
            lines.append(
                f"{data['doc']} | {data['nom']} (DOF {data.get('dof', '')}, {data.get('arts', '')} arts., {data.get('total_sections', len(data['items']))} secciones)"
            )
        else:
            meta_parts = [
                f"total={data['total']}" if "total" in data else None,
                f"coincidencias={data['match_total']}" if data.get("match_total") is not None else None,
                f"exitosas={data['exitosas']} fallidas={data['fallidas']}" if "exitosas" in data else None,
                f"no_leidas={data['unread_count']} reglas={data['rules_count']}" if "unread_count" in data else None,
            ]
            lines.append("Resultados: " + (", ".join(p for p in meta_parts if p) or str(len(data["items"]))))
        for idx, item in enumerate(data["items"], start=1):
            lines.extend(_format_item_text(idx, item))
        if data.get("nota_truncado"):
            lines.extend(["", f"Nota: {data['nota_truncado']}"])
        return "\n".join(lines) + "\n"

    lines = []
    for k, v in data.items():
        if isinstance(v, dict):
            lines.append(f"{k}:")
            for sk, sv in v.items():
                lines.append(f"  {sk}: {_format_scalar(sv)}")
        elif isinstance(v, list):
            lines.append(f"{k}: {_format_scalar(v)}")
        else:
            lines.append(f"{k}: {v}")
    return "\n".join(lines) + "\n"


def _serialize(data: dict[str, Any], fmt: str) -> str:
    if fmt == "text":
        return _format_text(data)
    if fmt == "json-min":
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
    return json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"


def emit(
    payload: dict[str, Any],
    *,
    exit_code: ExitCode = ExitCode.OK,
    fmt: str | None = None,
    fields: str | None = None,
    limit: int | None = None,
    out: Path | None = None,
) -> NoReturn:
    """Escribe la salida al stdout o a disco y sale con el ExitCode estricto."""
    try:
        resolved_fmt = resolve_format(fmt)
    except ValueError as exc:
        emit_error("INVALID_INPUT", str(exc), ExitCode.INVALID_INPUT, fmt=None)
    limited = _apply_limit(payload, limit)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        written_text = json.dumps(limited, ensure_ascii=False, indent=2, default=str) + "\n"
        out.write_text(written_text, encoding="utf-8")
        written_bytes = len(written_text.encode("utf-8"))
        if fields:
            receipt = apply_fields_and_limit(limited, fields, None)
            receipt["saved"] = str(out)
        else:
            receipt = {
                k: limited[k] for k in ("ok", "code", "sev", "rp", "hso") if k in limited
            }
            receipt["saved"] = str(out)
            receipt["bytes"] = written_bytes
        sys.stdout.write(_serialize(receipt, resolved_fmt))
    else:
        filtered = apply_fields_and_limit(limited, fields, None)
        sys.stdout.write(_serialize(filtered, resolved_fmt))

    sys.stdout.flush()
    raise typer.Exit(code=int(exit_code))


def emit_error(
    code: str,
    msg: str,
    exit_code: ExitCode,
    *,
    fmt: str | None = None,
    extra: dict[str, Any] | None = None,
) -> NoReturn:
    """Emite error estructurado bajo el mismo contrato JSON."""
    payload: dict[str, Any] = {"ok": False, "code": code, "sev": "BLOCK", "err": msg}
    if extra:
        payload.update(extra)
    try:
        resolved = fmt if fmt in {"json-min", "json", "text"} else None
    except Exception:
        resolved = None
    emit(payload, exit_code=exit_code, fmt=resolved)
