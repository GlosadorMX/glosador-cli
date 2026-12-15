"""Gestion local de perfiles aislados por usuario/despacho sin secretos en disco."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from lex_core.models import PolicyStance

PROFILE_SCHEMA_VERSION = "glosador.profile.v1"
USER_RULEPACK_SCHEMA_VERSION = "glosador.user_rulepack.v1"
DEFAULT_MCP_URL = "https://mcp.glosador.com.mx/mcp"
PROFILE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_FORBIDDEN_ENV_PREFIXES = ("GLOSADOR_SK_", "SK_LIVE_", "SK_TEST_", "BEARER_")

EntityRole = Literal["desarrollador", "comercializador", "broker", "notaria"]
CrmSource = Literal["hubspot", "salesforce", "pipedrive", "zoho", "webhook_generico", "csv_json"]
CheckModule = Literal["pld_tx", "fiscal", "screening", "bc", "nom247", "privacidad"]
DEFAULT_CHECKS_ENABLED: list[CheckModule] = [
    "pld_tx",
    "fiscal",
    "screening",
    "bc",
    "nom247",
    "privacidad",
]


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
    display_name: str | None = None
    vertical: Literal["inmobiliario-mx"] = "inmobiliario-mx"
    rulepack_version: str = "2026.12.01"
    stance: PolicyStance = "conservadora"
    entity_role: EntityRole = "desarrollador"
    entidad_federativa: str | None = None
    crm_source: CrmSource = "csv_json"
    screening_threshold: float = Field(default=0.78, ge=0.70, le=0.95)
    internal_alert_pct: int = Field(default=100, ge=50, le=100)
    checks_enabled: list[CheckModule] = Field(default_factory=lambda: list(DEFAULT_CHECKS_ENABLED))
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

    @field_validator("checks_enabled")
    @classmethod
    def _check_modules(cls, value: list[CheckModule]) -> list[CheckModule]:
        deduped = list(dict.fromkeys(value))
        if not deduped:
            raise ValueError("checks_enabled debe incluir al menos un modulo.")
        return deduped

    @field_validator("display_name", "entidad_federativa")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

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


def default_parameters_path(profile_name: str | None = None, home: Path | None = None) -> Path:
    """Ruta por defecto de parametros bitemporales sincronizados."""
    if profile_name is not None:
        return profile_dir(profile_name, home) / "parameters" / "latest.json"
    return (home or get_glosador_home()) / "parameters" / "latest.json"


def default_synced_rulepack_path(
    slug: str, profile_name: str | None = None, home: Path | None = None
) -> Path:
    """Ruta local de un rulepack descargado bajo autenticacion."""
    safe_slug = validate_profile_name(slug)
    if profile_name is not None:
        return profile_dir(profile_name, home) / "rulepacks" / f"{safe_slug}.json"
    return (home or get_glosador_home()) / "rulepacks" / f"{safe_slug}.json"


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
        "display_name": profile.display_name,
        "active": profile.name == active_name,
        "vertical": profile.vertical,
        "rulepack_version": profile.rulepack_version,
        "stance": profile.stance,
        "entity_role": profile.entity_role,
        "entidad_federativa": profile.entidad_federativa,
        "crm_source": profile.crm_source,
        "screening_threshold": profile.screening_threshold,
        "internal_alert_pct": profile.internal_alert_pct,
        "checks_enabled": list(profile.checks_enabled),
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


class UserRulepackExport(BaseModel):
    """Contrato portable ``glosador.user_rulepack.v1`` exportado desde la WebApp."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["glosador.user_rulepack.v1"]
    slug: str
    display_name: str | None = None
    vertical: Literal["inmobiliario-mx"] = "inmobiliario-mx"
    rulepack_version: Literal["2026.12.01"] = "2026.12.01"
    stance: PolicyStance = "conservadora"
    entity_role: EntityRole = "desarrollador"
    entidad_federativa: str | None = None
    crm_source: CrmSource = "csv_json"
    screening_threshold: float = Field(default=0.78, ge=0.70, le=0.95)
    internal_alert_pct: int = Field(default=100, ge=50, le=100)
    watchlists_mode: Literal["demo", "auto"] = "auto"
    checks_enabled: list[CheckModule] = Field(default_factory=lambda: list(DEFAULT_CHECKS_ENABLED))
    mcp_url: str = DEFAULT_MCP_URL
    api_key_env: str = "GLOSADOR_API_KEY"
    exported_at: str | None = None
    sha256: str | None = None

    @field_validator("slug")
    @classmethod
    def _check_slug(cls, value: str) -> str:
        return validate_profile_name(value)

    @field_validator("checks_enabled")
    @classmethod
    def _check_export_modules(cls, value: list[CheckModule]) -> list[CheckModule]:
        deduped = list(dict.fromkeys(value))
        if not deduped:
            raise ValueError("checks_enabled debe incluir al menos un modulo.")
        return deduped

    @field_validator("api_key_env")
    @classmethod
    def _check_export_api_key_env(cls, value: str) -> str:
        cleaned = value.strip()
        upper = cleaned.upper()
        if "GLOSADOR_SK_" in upper or any(upper.startswith(p) for p in _FORBIDDEN_ENV_PREFIXES):
            raise ValueError("api_key_env nunca debe contener un secreto.")
        if not ENV_VAR_NAME_RE.fullmatch(cleaned):
            raise ValueError("api_key_env invalida.")
        return cleaned

    def to_user_profile(self) -> UserProfile:
        return UserProfile(
            name=self.slug,
            display_name=self.display_name,
            vertical=self.vertical,
            rulepack_version=self.rulepack_version,
            stance=self.stance,
            entity_role=self.entity_role,
            entidad_federativa=self.entidad_federativa,
            crm_source=self.crm_source,
            screening_threshold=self.screening_threshold,
            internal_alert_pct=self.internal_alert_pct,
            checks_enabled=self.checks_enabled,
            watchlists_mode=self.watchlists_mode,
            mcp_url=self.mcp_url,
            api_key_env=self.api_key_env,
        )


def compute_user_rulepack_sha256(data: dict[str, Any]) -> str:
    """Calcula el SHA-256 canonico del payload ``glosador.user_rulepack.v1`` (excluyendo ``sha256``)."""
    unsigned = {k: v for k, v in data.items() if k != "sha256"}
    canonical = json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def import_user_rulepack_file(
    path: Path,
    *,
    overwrite: bool = False,
    activate: bool = True,
    home: Path | None = None,
) -> tuple[UserProfile, Path]:
    """Valida SHA-256 (si viene declarado), importa y persiste un ``glosador.user_rulepack.v1``."""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("El archivo de rulepack debe ser un objeto JSON.")
    declared_sha = raw.get("sha256")
    if declared_sha is not None and str(declared_sha).strip():
        expected_sha = compute_user_rulepack_sha256(raw)
        if str(declared_sha).strip().lower() != expected_sha.lower():
            raise ValueError(
                f"SHA256_MISMATCH: integridad invalida en {path.name} "
                f"(esperado {expected_sha}, declarado {declared_sha})."
            )
    exported = UserRulepackExport.model_validate(raw)
    prof = exported.to_user_profile()
    cfg_path = save_profile(prof, activate=activate, overwrite=overwrite, home=home)
    return prof, cfg_path
