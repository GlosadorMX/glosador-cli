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
    if fmt not in {"json-min", "json"}:
        raise ValueError(f"Formato no soportado: {fmt}. Usa json-min o json.")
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


def _serialize(data: dict[str, Any], fmt: str) -> str:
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
        resolved = fmt if fmt in {"json-min", "json"} else None
    except Exception:
        resolved = None
    emit(payload, exit_code=exit_code, fmt=resolved)
