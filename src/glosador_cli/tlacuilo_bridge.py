"""Puente seguro sin shell (`shell=False`) para invocacion desde Tlacuilo."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

from glosador_cli.profiles import DEFAULT_MCP_URL

TLACUILO_ALLOWED_READ: frozenset[tuple[str, str]] = frozenset(
    {
        ("ley", "buscar"),
        ("ley", "estructura"),
        ("ley", "leer"),
        ("ley", "leer-batch"),
        ("dof", "consultar"),
        ("dof", "consultar-batch"),
        ("juris", "consultar"),
        ("biblioteca", "consultar"),
        ("radar", "consultar"),
    }
)

TLACUILO_ALLOWED_WRITE_ACTIONS: dict[tuple[str, str], frozenset[str] | None] = {
    ("biblioteca", "gestionar"): frozenset({"crear_carpeta", "agregar_documentos"}),
    ("radar", "gestionar"): frozenset({"crear"}),
    ("feedback", "enviar"): None,
}

FORBIDDEN_FLAGS: frozenset[str] = frozenset(
    {"--out", "--rulepack", "--profile", "--raw", "--contenido-file", "--input"}
)


def validate_tlacuilo_argv(argv: list[str]) -> list[str]:
    """Valida que argv pertenezca estrictamente a la lista blanca de Tlacuilo."""
    if not isinstance(argv, list) or len(argv) < 2 or not all(isinstance(x, str) for x in argv):
        raise PermissionError("Invocacion CLI invalida: se requiere [<grupo>, <subcomando>, ...].")

    for tok in argv:
        flag_name = tok.split("=", 1)[0].strip()
        if flag_name in FORBIDDEN_FLAGS:
            raise PermissionError(f"Bandera no permitida para Tlacuilo: {flag_name}")

    pair = (argv[0].strip(), argv[1].strip())
    if pair in TLACUILO_ALLOWED_READ:
        return list(argv)

    if pair in TLACUILO_ALLOWED_WRITE_ACTIONS:
        allowed_actions = TLACUILO_ALLOWED_WRITE_ACTIONS[pair]
        if allowed_actions is not None:
            action = next((a.strip() for a in argv[2:] if not a.startswith("-")), "")
            if action not in allowed_actions:
                raise PermissionError(
                    f"Accion no permitida para Tlacuilo en {' '.join(pair)}: {action or '<vacia>'}"
                )
        return list(argv)

    raise PermissionError(f"Comando no autorizado para Tlacuilo: {' '.join(pair)}")


def run_tlacuilo_cli(
    argv: list[str],
    *,
    bearer_token: str,
    mcp_url: str = DEFAULT_MCP_URL,
    timeout: float = 45.0,
    executable: list[str] | None = None,
) -> dict[str, Any]:
    """Ejecuta `glosador --structured --format json-min` en subproceso aislado sin shell."""
    safe_argv = validate_tlacuilo_argv(argv)
    if not bearer_token or not bearer_token.strip():
        raise PermissionError("Se requiere bearer_token efimero para ejecutar el puente Tlacuilo.")

    cmd_prefix = list(executable) if executable else [sys.executable, "-m", "glosador_cli.app"]
    full_cmd = [*cmd_prefix, "--structured", "--format", "json-min", *safe_argv]

    env = os.environ.copy()
    env["GLOSADOR_API_KEY"] = bearer_token.strip()
    env["GLOSADOR_NO_DOTENV"] = "1"
    env["GLOSADOR_MCP_URL"] = mcp_url.strip()
    env.pop("GLOSADOR_PROFILE", None)

    proc = subprocess.run(
        full_cmd,
        shell=False,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if proc.returncode != 0:
        err_detail = proc.stdout.strip() or proc.stderr.strip() or f"exit={proc.returncode}"
        raise RuntimeError(f"Puente Tlacuilo fallo (exit {proc.returncode}): {err_detail[:240]}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Salida no JSON desde glosador-cli: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Salida inesperada desde glosador-cli (se esperaba objeto JSON).")
    return parsed
