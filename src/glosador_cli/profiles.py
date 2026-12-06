"""Gestion local de perfiles aislados por usuario/despacho sin secretos en disco."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from lex_core.models import PolicyStance

PROFILE_SCHEMA_VERSION = "glosador.profile.v1"
DEFAULT_MCP_URL = "https://mcp.glosador.com.mx/mcp"
PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_FORBIDDEN_ENV_PREFIXES = ("GLOSADOR_SK_", "SK_LIVE_", "SK_TEST_", "BEARER_")


def validate_profile_name(name: str) -> str:
    """Valida que el nombre de perfil sea un slug seguro sin traversal."""
    cleaned = name.strip()
    if not PROFILE_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Nombre de perfil invalido: usa solo [a-z0-9_-] (1 a 32 chars, iniciando con [a-z0-9])."
        )
    return cleaned


class UserProfile(BaseModel):
    """Configuracion no secreta de un usuario o despacho en ~/.glosador."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["glosador.profile.v1"] = PROFILE_SCHEMA_VERSION
    name: str
    stance: PolicyStance = "conservadora"
    default_format: Literal["json-min", "json", "text"] | None = None
    rulepack_path: str | None = None
    watchlists_mode: Literal["demo", "auto"] = "demo"
    mcp_url: str = DEFAULT_MCP_URL
    api_key_env: str = "GLOSADOR_API_KEY"
    created_at: str = Field(default_factory=lambda: date.today().isoformat())

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return validate_profile_name(value)

    @field_validator("mcp_url")
    @classmethod
    def _check_mcp_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise ValueError(
                "mcp_url invalida: debe iniciar con https://, http://localhost o http://127.0.0.1."
            )
        return cleaned

    @field_validator("api_key_env")
    @classmethod
    def _check_api_key_env(cls, value: str) -> str:
        cleaned = value.strip()
        upper = cleaned.upper()
        if "GLOSADOR_SK_" in upper or any(upper.startswith(p) for p in _FORBIDDEN_ENV_PREFIXES):
            raise ValueError(
                "api_key_env debe ser el nombre de una variable de entorno, nunca un secreto."
            )
        if not ENV_VAR_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                "api_key_env invalida: usa nombre de variable de entorno [A-Z][A-Z0-9_]{1,63}."
            )
        return cleaned

    @field_validator("rulepack_path")
    @classmethod
    def _normalize_rulepack_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


def get_glosador_home() -> Path:
    """Devuelve GLOSADOR_HOME (si existe) o ~/.glosador."""
    raw = os.getenv("GLOSADOR_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".glosador"


def _profiles_root(home: Path | None = None) -> Path:
    return (home or get_glosador_home()) / "profiles"


def _active_pointer_path(home: Path | None = None) -> Path:
    return (home or get_glosador_home()) / "active.json"


def profile_dir(name: str, home: Path | None = None) -> Path:
    """Directorio aislado para un perfil validado."""
    safe = validate_profile_name(name)
    return _profiles_root(home) / safe


def profile_json_path(name: str, home: Path | None = None) -> Path:
    return profile_dir(name, home) / "profile.json"


def profile_watchlists_path(name: str, home: Path | None = None) -> Path:
    return profile_dir(name, home) / "watchlists" / "latest.json"


def default_watchlists_path(profile_name: str | None = None, home: Path | None = None) -> Path:
    """Ruta por defecto de watchlists sincronizadas (aislada por perfil si hay uno activo)."""
    if profile_name is not None:
        return profile_watchlists_path(profile_name, home)
    return (home or get_glosador_home()) / "watchlists" / "latest.json"


def get_active_profile_name(home: Path | None = None) -> str | None:
    pointer = _active_pointer_path(home)
    if not pointer.is_file():
        return None
    try:
        raw = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Archivo active.json invalido en {pointer}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"active.json debe ser un objeto JSON en {pointer}.")
    active = raw.get("active_profile")
    if active is None or active == "":
        return None
    if not isinstance(active, str):
        raise ValueError("active_profile en active.json debe ser cadena.")
    return validate_profile_name(active)


def set_active_profile_name(name: str, home: Path | None = None) -> Path:
    safe = validate_profile_name(name)
    cfg_path = profile_json_path(safe, home)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Perfil no encontrado: {safe}")
    pointer = _active_pointer_path(home)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(
        json.dumps({"active_profile": safe}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return pointer


def list_profiles(home: Path | None = None) -> list[str]:
    root = _profiles_root(home)
    if not root.is_dir():
        return []
    names: list[str] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not PROFILE_NAME_RE.fullmatch(child.name):
            continue
        if (child / "profile.json").is_file():
            names.append(child.name)
    return names


def load_profile(name: str, home: Path | None = None) -> UserProfile:
    safe = validate_profile_name(name)
    cfg_path = profile_json_path(safe, home)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Perfil no encontrado: {safe}")
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    prof = UserProfile.model_validate(raw)
    if prof.name != safe:
        raise ValueError(f"Inconsistencia en perfil {safe}: name={prof.name}")
    return prof


def save_profile(
    profile: UserProfile,
    *,
    activate: bool = True,
    overwrite: bool = False,
    home: Path | None = None,
) -> Path:
    cfg_path = profile_json_path(profile.name, home)
    if cfg_path.is_file() and not overwrite:
        raise FileExistsError(f"El perfil '{profile.name}' ya existe (usa --overwrite para reemplazar).")
    pdir = profile_dir(profile.name, home)
    (pdir / "watchlists").mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(profile.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if activate:
        set_active_profile_name(profile.name, home)
    return cfg_path


def resolve_active_profile(
    explicit_name: str | None = None, home: Path | None = None
) -> tuple[UserProfile | None, Path | None]:
    """Resuelve perfil por prioridad: --profile -> GLOSADOR_PROFILE -> active.json -> None."""
    env_name = os.getenv("GLOSADOR_PROFILE", "").strip() or None
    chosen = explicit_name.strip() if (explicit_name and explicit_name.strip()) else env_name
    if chosen is not None:
        safe = validate_profile_name(chosen)
        return load_profile(safe, home), profile_dir(safe, home)

    active = get_active_profile_name(home)
    if active is None:
        return None, None
    return load_profile(active, home), profile_dir(active, home)


def check_api_key_configured(api_key_env: str = "GLOSADOR_API_KEY") -> tuple[bool, str]:
    """Verifica si la variable de API key esta configurada sin exponer nunca su valor."""
    if os.getenv(api_key_env, "").strip():
        return True, f"env:{api_key_env}"
    if os.getenv("GLOSADOR_NO_DOTENV") != "1":
        env_file = Path.cwd() / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                if k.strip() == api_key_env and v.strip().strip('"').strip("'"):
                    return True, f"dotenv:{api_key_env}"
    return False, "none"


def profile_summary_dict(
    profile: UserProfile, *, active_name: str | None, home: Path | None = None
) -> dict[str, Any]:
    """Resumen no secreto del perfil para salida CLI."""
    configured, source = check_api_key_configured(profile.api_key_env)
    wl_path = profile_watchlists_path(profile.name, home)
    return {
        "name": profile.name,
        "active": profile.name == active_name,
        "stance": profile.stance,
        "default_format": profile.default_format,
        "rulepack_path": profile.rulepack_path,
        "watchlists_mode": profile.watchlists_mode,
        "watchlists_path": str(wl_path),
        "watchlists_synced": wl_path.is_file(),
        "mcp_url": profile.mcp_url,
        "api_key_env": profile.api_key_env,
        "api_key_configured": configured,
        "api_key_source": source,
        "path": str(profile_json_path(profile.name, home)),
    }
