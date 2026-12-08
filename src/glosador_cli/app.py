"""Punto de entrada Typer de `glosador` CLI."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import typer
import typer.core
from pydantic import ValidationError

click = typer.core._click
click_exceptions = typer._click.exceptions

from glosador_cli import __version__
from glosador_cli.contract import ExitCode, emit, emit_error, ensure_utf8_stdio
from glosador_cli.mcp_commands import mcp_command_schemas, register_mcp_commands
from glosador_cli.profiles import (
    DEFAULT_MCP_URL,
    UserProfile,
    check_api_key_configured,
    default_watchlists_path,
    get_active_profile_name,
    get_glosador_home,
    import_user_rulepack_file,
    list_profiles,
    load_profile,
    profile_summary_dict,
    resolve_active_profile,
    save_profile,
    set_active_profile_name,
)
from lex_core.beneficial_owner import check_bc
from lex_core.compliance import check_fiscal, check_tx
from lex_core.crm_adapters import CRM_FORMATS, ROLE_DEFAULT_ACTIVITY, normalize_crm_payload
from lex_core.crm_audit import evaluate_crm_batch
from lex_core.crm_server import create_crm_http_server, is_loopback_host
from lex_core.models import (
    BcInput,
    Dictamen,
    FiscalInput,
    Nom247Input,
    PolicyStance,
    PrivacidadInput,
    ScreenTarget,
    TxInput,
)
from lex_core.nom247_privacidad import check_nom247, check_privacidad
from lex_core.rulepack import (
    DEFAULT_VERSION,
    RulepackStaleError,
    get_bundle_dir,
    list_corpus_refs,
    load_corpus_entry,
    load_rulepack,
    load_watchlist_bundle,
    verify_rulepack_bundle,
)
from lex_core.screening import extract_targets_from_crm, screen_target

ensure_utf8_stdio()

_EXIT_CODES_EPILOG = (
    "Codigos de salida:\n"
    "  0  Limpio / OK\n"
    "  2  Alerta (WARN) o bloqueo normativo (BLOCK)\n"
    "  3  Entrada invalida, error de uso o bandera/comando desconocido\n"
    "  4  Rulepack vencido para la fecha evaluada\n"
    "  5  Error de autenticacion o plan (GLOSADOR_API_KEY)\n"
    "  6  Fuente no verificable o integridad SHA-256 invalida"
)


def _epilog(examples: list[str]) -> str:
    joined = "\n".join(f"  {ex}" for ex in examples)
    return f"\b\nEjemplos:\n{joined}\n\n\b\n{_EXIT_CODES_EPILOG}"


class _GlosadorGroup(typer.core.TyperGroup):
    """Grupo Typer/Click que asigna ExitCode.INVALID_INPUT (3) a errores de uso."""

    def main(
        self,
        args: Any = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        **extra: Any,
    ) -> Any:
        if not standalone_mode:
            return super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
        try:
            rv = super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
        except click_exceptions.UsageError as exc:
            # Evita colision entre el exit 2 nativo de Click y ExitCode.ALERT (2).
            exc.exit_code = int(ExitCode.INVALID_INPUT)
            exc.show()
            sys.exit(exc.exit_code)
        except click_exceptions.ClickException as exc:
            exc.show()
            sys.exit(exc.exit_code)
        except typer.Abort:
            click.echo("Aborted!", file=sys.stderr)
            sys.exit(1)
        sys.exit(rv if isinstance(rv, int) else 0)


_TYPER_KW: dict[str, Any] = {
    "cls": _GlosadorGroup,
    "rich_markup_mode": None,
    "pretty_exceptions_enable": False,
    "add_completion": False,
    "context_settings": {"help_option_names": ["-h", "--help"]},
}

app = typer.Typer(
    help=(
        "CLI compacto de Glosador para agentes de IA, busqueda juridica y compliance local.\n\n"
        "Fuera de TTY emite JSON en una linea (--format json-min) sin codigos ANSI. "
        "El vertical `compliance` corre 100% en local sin red ni envio de PII."
    ),
    epilog=_epilog([
        'glosador ley buscar "LFPIORPI" --limit 5',
        "glosador ley leer lfpiorpi --art 32 --fraccion I",
        'glosador dof consultar "UMA 2026" --limit 2',
        'glosador juris consultar "beneficiario controlador" --limit 3',
        "glosador doctor",
    ]),
    **_TYPER_KW,
)
profile_app = typer.Typer(
    help="Perfiles locales aislados por usuario o despacho (sin secretos en disco).",
    epilog=_epilog([
        "glosador profile init despacho_a --stance conservadora --watchlists-mode auto",
        "glosador profile list",
        "glosador profile show",
        "glosador profile use despacho_a",
    ]),
    **_TYPER_KW,
)
compliance_app = typer.Typer(
    help="Motor local determinista de compliance inmobiliario (100% offline, 0 PII).",
    epilog=_epilog([
        "glosador compliance rulepack-verify --fecha 2026-12-05",
        "glosador compliance cite lfpiorpi:32",
        "glosador compliance check-tx --input examples/tx_apartado.json",
        "glosador compliance check-crm --input examples/crm_clientes_dificiles.json",
    ]),
    **_TYPER_KW,
)
sync_app = typer.Typer(
    help="Sincronizacion local de cortes de listas publicas con validacion SHA-256.",
    epilog=_epilog([
        "glosador sync lists --source corte.json --sha256 <hash>",
        "glosador sync lists --source https://.../latest.json",
    ]),
    **_TYPER_KW,
)
auth_app = typer.Typer(
    help="Autenticacion OAuth 2.1 (PKCE S256 en navegador) para Glosador CLI.",
    epilog=_epilog([
        "glosador auth login",
        "glosador auth login --write --format json",
        "glosador auth status",
        "glosador auth logout",
    ]),
    **_TYPER_KW,
)

app.add_typer(profile_app, name="profile", short_help="Perfiles locales aislados por usuario.")
app.add_typer(auth_app, name="auth", short_help="Sesion OAuth 2.1 en navegador.")
app.add_typer(compliance_app, name="compliance", short_help="Motor local de compliance (0 red, 0 PII).")
app.add_typer(sync_app, name="sync", short_help="Sincronizacion de cortes de listas publicas.")


@dataclass
class _GlobalOpts:
    fmt: str | None = None
    fields: str | None = None
    limit: int | None = None
    out: Path | None = None
    rulepack: Path | None = None
    profile: str | None = None
    raw: bool = False
    structured: bool = False


def _opts(ctx: typer.Context) -> _GlobalOpts:
    obj = ctx.obj
    return obj if isinstance(obj, _GlobalOpts) else _GlobalOpts()


def _pick(local: Any, global_val: Any, default: Any = None) -> Any:
    if local is not None:
        return local
    if global_val is not None:
        return global_val
    return default


def _resolve_profile_or_exit(
    opts: _GlobalOpts, *, explicit: str | None = None, fmt: str | None = None
) -> tuple[UserProfile | None, Path | None]:
    chosen = explicit if explicit is not None else opts.profile
    try:
        return resolve_active_profile(chosen)
    except (FileNotFoundError, ValueError, ValidationError, OSError) as exc:
        emit_error("INVALID_PROFILE", str(exc), ExitCode.INVALID_INPUT, fmt=fmt)


def _resolve_fmt(local_fmt: str | None, opts: _GlobalOpts, prof: UserProfile | None) -> str | None:
    return _pick(local_fmt, opts.fmt, prof.default_format if prof else None)


def _resolve_rp(local_rp: Path | None, opts: _GlobalOpts, prof: UserProfile | None) -> Path | None:
    prof_rp = Path(prof.rulepack_path) if (prof and prof.rulepack_path) else None
    return _pick(local_rp, opts.rulepack, prof_rp)


def _resolve_watchlists_args(
    local_wl: Path | None, prof: UserProfile | None
) -> tuple[Path | None, Path]:
    auto_dest = default_watchlists_path(prof.name if prof else None)
    if local_wl is not None:
        return local_wl, auto_dest
    if prof is not None and prof.watchlists_mode == "auto":
        return Path("auto"), auto_dest
    return None, auto_dest


def _version_callback(value: bool) -> None:
    if value:
        emit(
            {
                "ok": True,
                "name": "glosador-cli",
                "version": __version__,
                "rulepack": DEFAULT_VERSION,
            },
            exit_code=ExitCode.OK,
        )


@app.callback(invoke_without_command=True)
def _root_callback(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Muestra version JSON y sale con codigo 0.",
    ),
    format: str | None = typer.Option(
        None, "--format", help="Formato de salida: json-min, json o text (default json-min no-TTY)."
    ),
    fields: str | None = typer.Option(
        None, "--fields", help="Llaves top-level separadas por coma para recortar salida."
    ),
    limit: int | None = typer.Option(
        None, "--limit", help="Maximo de elementos en listas (items[])."
    ),
    out: Path | None = typer.Option(
        None, "--out", help="Guarda la salida completa en disco y emite recibo corto."
    ),
    rulepack: Path | None = typer.Option(
        None, "--rulepack", help="Ruta JSON o directorio de Rulepack local."
    ),
    profile: str | None = typer.Option(
        None, "--profile", help="Perfil local a usar (sobreescribe GLOSADOR_PROFILE y active.json)."
    ),
    raw: bool = typer.Option(
        False, "--raw", help="Devuelve envelope crudo del servidor MCP en comandos remotos."
    ),
    structured: bool = typer.Option(
        False,
        "--structured",
        help="Preserva bloques estructurados (tablas/formulas/citabilidad) podando vectores.",
    ),
) -> None:
    ctx.obj = _GlobalOpts(
        fmt=format,
        fields=fields,
        limit=limit,
        out=out,
        rulepack=rulepack,
        profile=profile,
        raw=raw,
        structured=structured,
    )
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help(), nl=False)
        raise typer.Exit(code=int(ExitCode.OK))


def _group_help_if_empty(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help(), nl=False)
        raise typer.Exit(code=int(ExitCode.OK))


@profile_app.callback(invoke_without_command=True)
def _profile_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


@auth_app.callback(invoke_without_command=True)
def _auth_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


register_mcp_commands(
    app,
    typer_kw=_TYPER_KW,
    epilog_fn=_epilog,
    group_help_fn=_group_help_if_empty,
    opts_fn=_opts,
    pick_fn=_pick,
    resolve_profile_fn=_resolve_profile_or_exit,
    resolve_fmt_fn=_resolve_fmt,
)


@compliance_app.callback(invoke_without_command=True)
def _compliance_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


@sync_app.callback(invoke_without_command=True)
def _sync_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


def _read_raw_text_input(path_arg: str, *, fmt: str | None) -> str:
    try:
        if path_arg == "-":
            return sys.stdin.read()
        p = Path(path_arg)
        if not p.is_file():
            emit_error(
                "INVALID_INPUT", f"Archivo no encontrado: {path_arg}", ExitCode.INVALID_INPUT, fmt=fmt
            )
        return p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        emit_error("INVALID_INPUT", f"No se pudo leer entrada: {exc}", ExitCode.INVALID_INPUT, fmt=fmt)


def _read_json_input(path_arg: str, *, fmt: str | None) -> dict[str, Any]:
    try:
        if path_arg == "-":
            raw_text = sys.stdin.read()
        else:
            p = Path(path_arg)
            if not p.is_file():
                emit_error(
                    "INVALID_INPUT", f"Archivo no encontrado: {path_arg}", ExitCode.INVALID_INPUT, fmt=fmt
                )
            raw_text = p.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        emit_error("INVALID_INPUT", f"JSON invalido: {exc.msg}", ExitCode.INVALID_INPUT, fmt=fmt)
    except OSError as exc:
        emit_error("INVALID_INPUT", f"No se pudo leer entrada: {exc}", ExitCode.INVALID_INPUT, fmt=fmt)
    if not isinstance(data, dict):
        emit_error("INVALID_INPUT", "La entrada JSON debe ser un objeto.", ExitCode.INVALID_INPUT, fmt=fmt)
    return data


def _load_rp_or_exit(rp_path: Path | None, *, fmt: str | None):
    try:
        return load_rulepack(rp_path)
    except (OSError, ValueError, ValidationError) as exc:
        emit_error("INVALID_RULEPACK", f"Rulepack invalido: {exc}", ExitCode.INVALID_INPUT, fmt=fmt)


def _run_compliance(
    *,
    input_path: str,
    model_cls: type[TxInput] | type[FiscalInput] | type[Nom247Input] | type[PrivacidadInput],
    evaluator: Any,
    opts: _GlobalOpts,
    fmt: str | None,
    fields: str | None,
    out: Path | None,
    rulepack_path: Path | None,
    overrides: dict[str, Any] | None = None,
) -> None:
    pre_fmt = _pick(fmt, opts.fmt)
    prof, _ = _resolve_profile_or_exit(opts, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(fmt, opts, prof)
    resolved_fields = _pick(fields, opts.fields)
    resolved_out = _pick(out, opts.out)
    resolved_rp = _resolve_rp(rulepack_path, opts, prof)

    raw_data = _read_json_input(input_path, fmt=resolved_fmt)
    if model_cls is FiscalInput and "stance" not in raw_data and prof is not None:
        raw_data["stance"] = prof.stance
    if overrides:
        raw_data.update({k: v for k, v in overrides.items() if v is not None})
    try:
        parsed = model_cls.model_validate(raw_data)
    except ValidationError as exc:
        emit_error(
            "INVALID_INPUT",
            "Entrada invalida contra el esquema.",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
            extra={"details": exc.errors(include_url=False, include_context=False)},
        )

    rp = _load_rp_or_exit(resolved_rp, fmt=resolved_fmt)
    try:
        dictamen = evaluator(parsed, rp)
    except RulepackStaleError as exc:
        emit_error(
            "RULEPACK_STALE",
            str(exc),
            ExitCode.RULEPACK_STALE,
            fmt=resolved_fmt,
            extra={"rp": rp.version},
        )

    payload = dictamen.model_dump(mode="json")
    code = ExitCode.OK if dictamen.ok else ExitCode.ALERT
    emit(payload, exit_code=code, fmt=resolved_fmt, fields=resolved_fields, out=resolved_out)


@compliance_app.command(
    "check-tx",
    short_help="Umbral 8,025 UMA, ventana 6M y efectivo LFPIORPI.",
    epilog=_epilog([
        "glosador compliance check-tx --input examples/tx_apartado.json",
        "glosador compliance check-tx --input examples/tx_apartado.json --fields ok,code,sev,fund",
    ]),
)
def cmd_check_tx(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="Archivo JSON TxInput o '-' para leer stdin."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack JSON o dir alternativo."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda el dictamen completo en disco."),
) -> None:
    """Evalua operacion/apartado inmobiliario en local (umbral 8,025 UMA, 6M y Art. 32)."""
    _run_compliance(
        input_path=input,
        model_cls=TxInput,
        evaluator=check_tx,
        opts=_opts(ctx),
        fmt=format,
        fields=fields,
        out=out,
        rulepack_path=rulepack,
    )


@compliance_app.command(
    "check-fiscal",
    short_help="Prorrateo IVA, canario C-07 y efectivo LISR.",
    epilog=_epilog([
        "glosador compliance check-fiscal --input examples/tx_fiscal_mixto.json",
        "glosador compliance check-fiscal --input op.json --stance literal",
    ]),
)
def cmd_check_fiscal(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="Archivo JSON FiscalInput o '-' para stdin."),
    stance: PolicyStance | None = typer.Option(
        None, "--stance", help="Postura interpretativa: conservadora o literal (canario C-07)."
    ),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack JSON o dir alternativo."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda el dictamen completo en disco."),
) -> None:
    """Evalua prorrateo de IVA (casa habitacion vs comercial/condo-hotel) y efectivo LISR."""
    _run_compliance(
        input_path=input,
        model_cls=FiscalInput,
        evaluator=check_fiscal,
        opts=_opts(ctx),
        fmt=format,
        fields=fields,
        out=out,
        rulepack_path=rulepack,
        overrides={"stance": stance} if stance is not None else None,
    )


@compliance_app.command(
    "cite",
    short_help="Lee offline articulos congelados en corpus/.",
    epilog=_epilog([
        "glosador compliance cite --list",
        "glosador compliance cite lfpiorpi:32 --fields doc,art,dof,sha256",
    ]),
)
def cmd_compliance_cite(
    ctx: typer.Context,
    ref: str | None = typer.Argument(None, help="Referencia congelada (ej. lfpiorpi:32, cff:49_Bis)."),
    list_all: bool = typer.Option(False, "--list", help="Lista referencias congeladas en el Rulepack."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Directorio del Rulepack."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda el texto citado en disco."),
) -> None:
    """Lee offline articulos congelados en corpus/ y valida su SHA-256 (0 red)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)
    bundle_dir = get_bundle_dir(resolved_rp)
    rp = _load_rp_or_exit(bundle_dir, fmt=resolved_fmt)

    if list_all or not ref:
        emit(
            {"ok": True, "rp": rp.version, "refs": list_corpus_refs(bundle_dir)},
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=resolved_fields,
            out=resolved_out,
        )

    try:
        entry = load_corpus_entry(ref, bundle_dir)
    except KeyError as exc:
        emit_error("UNKNOWN_REF", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    except (OSError, ValueError) as exc:
        emit_error("CORPUS_CORRUPT", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    emit(
        {"ok": True, "rp": rp.version, **entry.model_dump(mode="json")},
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=resolved_fields,
        out=resolved_out,
    )


@compliance_app.command(
    "check-screen",
    short_help="Cruce local SAT, OFAC, PDN y Banco Mundial.",
    epilog=_epilog([
        "glosador compliance check-screen --input examples/crm_clientes_dificiles.json",
        "glosador compliance check-screen --input target.json --watchlists auto --threshold 0.80",
    ]),
)
def cmd_check_screen(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON ScreenTarget o lote CRM ('clientes') o '-'."),
    watchlists: Path | None = typer.Option(
        None, "--watchlists", help="Ruta JSON de listas locales o 'auto' para ~/.glosador/watchlists/latest.json."
    ),
    threshold: float = typer.Option(0.78, "--threshold", help="Umbral fuzzy de similitud (0.0 a 1.0)."),
    fecha: str | None = typer.Option(None, "--fecha", help="Fecha de evaluacion YYYY-MM-DD."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    limit: int | None = typer.Option(None, "--limit", help="Maximo de clientes en respuesta lote."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
) -> None:
    """Cruza prospectos o CRM completo contra listas locales (exacto + aproximado, 0 PII)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_limit = _pick(limit, o.limit)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)
    bundle_dir = get_bundle_dir(resolved_rp)
    rp = _load_rp_or_exit(bundle_dir, fmt=resolved_fmt)

    eval_date: date | None = None
    if fecha:
        try:
            eval_date = date.fromisoformat(fecha)
        except ValueError:
            emit_error("INVALID_INPUT", f"Fecha invalida: {fecha}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    wl_arg, auto_dest = _resolve_watchlists_args(watchlists, prof)
    try:
        wl_data = load_watchlist_bundle(bundle_dir, wl_arg, auto_path=auto_dest)
    except (OSError, ValueError) as exc:
        emit_error("INVALID_WATCHLIST", f"Watchlist invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    raw_data = _read_json_input(input, fmt=resolved_fmt)

    if isinstance(raw_data.get("clientes"), list):
        targets = extract_targets_from_crm(raw_data)
        items: list[dict[str, Any]] = []
        hits_count = 0
        try:
            for t in targets:
                d = screen_target(t, wl_data, rp, threshold=threshold, fecha=eval_date)
                matches = d.calc.get("matches", [])
                if not d.ok:
                    hits_count += 1
                items.append({
                    "id": t.id,
                    "nombre": t.nombre,
                    "ok": d.ok,
                    "code": d.code,
                    "sev": d.sev,
                    "matches_count": len(matches),
                    "listas": sorted({m["lista"] for m in matches}),
                    "top_match": matches[0] if matches else None,
                })
        except RulepackStaleError as exc:
            emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})

        has_block = any(it["sev"] == "BLOCK" for it in items)
        payload = {
            "ok": hits_count == 0,
            "code": "ALLOWED" if hits_count == 0 else ("SCREEN_BLOCK_HIT" if has_block else "SCREEN_REVIEW_HIT"),
            "sev": "INFO" if hits_count == 0 else ("BLOCK" if has_block else "WARN"),
            "total": len(items),
            "hits_count": hits_count,
            "rp": rp.version,
            "hso": True,
            "disclaimer": rp.disclaimer,
            "items": items,
        }
        emit(
            payload,
            exit_code=ExitCode.OK if hits_count == 0 else ExitCode.ALERT,
            fmt=resolved_fmt,
            fields=resolved_fields,
            limit=resolved_limit,
            out=resolved_out,
        )

    try:
        target = ScreenTarget.model_validate(raw_data)
    except ValidationError as exc:
        emit_error(
            "INVALID_INPUT",
            "Entrada invalida contra ScreenTarget.",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
            extra={"details": exc.errors(include_url=False, include_context=False)},
        )

    try:
        d = screen_target(target, wl_data, rp, threshold=threshold, fecha=eval_date)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})

    emit(
        d.model_dump(mode="json"),
        exit_code=ExitCode.OK if d.ok else ExitCode.ALERT,
        fmt=resolved_fmt,
        fields=resolved_fields,
        out=resolved_out,
    )


@compliance_app.command(
    "check-bc",
    short_help="Beneficiario Controlador (>15% CFF vs >25% PLD).",
    epilog=_epilog([
        "glosador compliance check-bc --input examples/bc_cli02.json",
        "glosador compliance check-bc --input examples/bc_cli02.json --stance literal",
    ]),
)
def cmd_check_bc(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON BcInput de grafo societario o '-'."),
    stance: PolicyStance | None = typer.Option(None, "--stance", help="Postura: conservadora o literal."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda dictamen completo en disco."),
) -> None:
    """Resuelve Beneficiario Controlador en cadenas/fideicomisos (LFPIORPI vs CFF)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)

    raw_data = _read_json_input(input, fmt=resolved_fmt)
    if stance is not None:
        raw_data["stance"] = stance
    elif "stance" not in raw_data and prof is not None:
        raw_data["stance"] = prof.stance

    try:
        parsed = BcInput.model_validate(raw_data)
    except ValidationError as exc:
        emit_error(
            "INVALID_INPUT",
            "Entrada invalida contra BcInput.",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
            extra={"details": exc.errors(include_url=False, include_context=False)},
        )

    rp = _load_rp_or_exit(resolved_rp, fmt=resolved_fmt)
    try:
        dictamen = check_bc(parsed, rp)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})
    except ValueError as exc:
        emit_error("INVALID_INPUT", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    emit(
        dictamen.model_dump(mode="json"),
        exit_code=ExitCode.OK if dictamen.ok else ExitCode.ALERT,
        fmt=resolved_fmt,
        fields=resolved_fields,
        out=resolved_out,
    )


@compliance_app.command(
    "check-crm",
    short_help="Auditoria integral de lote CRM con Semaforo Opaco.",
    epilog=_epilog([
        "glosador compliance check-crm --input examples/crm_clientes_dificiles.json",
        "glosador compliance check-crm --input examples/crm_hubspot_deal.json --crm-format hubspot",
        "glosador compliance check-crm --input examples/crm_leads_inmobiliarios.csv --crm-format csv",
    ]),
)
def cmd_check_crm(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON/CSV CRM (nativo, hubspot, salesforce, pipedrive, csv) o '-'."),
    crm_format: str = typer.Option(
        "auto",
        "--crm-format",
        help="Formato de entrada CRM: auto, native, flat-json, csv, hubspot, salesforce o pipedrive.",
    ),
    stance: PolicyStance | None = typer.Option(
        None, "--stance", help="Postura: conservadora o literal (default perfil o conservadora)."
    ),
    watchlists: Path | None = typer.Option(
        None, "--watchlists", help="Indice JSON de listas locales o 'auto'."
    ),
    threshold: float | None = typer.Option(
        None, "--threshold", help="Umbral fuzzy de similitud (0.0 a 1.0, default perfil o 0.78)."
    ),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    limit: int | None = typer.Option(None, "--limit", help="Maximo de clientes devueltos."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda auditoria completa en disco."),
) -> None:
    """Audita un lote CRM completo (PLD + Fiscal + Listas + BC + NOM-247 + LFPDPPP) con Semaforo Opaco (Art. 38)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_limit = _pick(limit, o.limit)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)
    resolved_stance: PolicyStance = stance or (prof.stance if prof is not None else "conservadora")
    resolved_threshold = threshold if threshold is not None else (prof.screening_threshold if prof is not None else 0.78)
    default_activity = (
        ROLE_DEFAULT_ACTIVITY.get(prof.entity_role, "compraventa_desarrollo")
        if prof is not None
        else "compraventa_desarrollo"
    )

    bundle_dir = get_bundle_dir(resolved_rp)
    rp = _load_rp_or_exit(bundle_dir, fmt=resolved_fmt)
    wl_arg, auto_dest = _resolve_watchlists_args(watchlists, prof)
    try:
        wl_data = load_watchlist_bundle(bundle_dir, wl_arg, auto_path=auto_dest)
    except (OSError, ValueError) as exc:
        emit_error("INVALID_WATCHLIST", f"Watchlist invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    raw_text = _read_raw_text_input(input, fmt=resolved_fmt)
    try:
        raw_data, detected_fmt = normalize_crm_payload(
            raw_text, crm_format=crm_format, default_activity=default_activity
        )
    except (ValueError, json.JSONDecodeError) as exc:
        emit_error("INVALID_INPUT", f"Entrada CRM invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    try:
        payload = evaluate_crm_batch(
            raw_data,
            rp,
            wl_data,
            stance=resolved_stance,
            threshold=resolved_threshold,
            checks_enabled=prof.checks_enabled if prof is not None else None,
            internal_alert_pct=prof.internal_alert_pct if prof is not None else 100,
            profile_name=prof.name if prof is not None else None,
            crm_format_used=detected_fmt,
        )
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})
    except (KeyError, TypeError, ValidationError, ValueError) as exc:
        emit_error("INVALID_INPUT", f"Registro CRM invalido: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    emit(
        payload,
        exit_code=ExitCode.OK if payload["ok"] else ExitCode.ALERT,
        fmt=resolved_fmt,
        fields=resolved_fields,
        limit=resolved_limit,
        out=resolved_out,
    )


@compliance_app.command(
    "crm-serve",
    short_help="Puente HTTP local (127.0.0.1) para evaluacion CRM.",
    epilog=_epilog([
        "glosador compliance crm-serve --port 8765",
        "glosador compliance crm-serve --profile desarrolladora_norte --port 8765",
    ]),
)
def cmd_crm_serve(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1", "--host", help="Host local loopback (127.0.0.1, localhost o ::1)."),
    port: int = typer.Option(8765, "--port", help="Puerto TCP local."),
    stance: PolicyStance | None = typer.Option(None, "--stance", help="Postura: conservadora o literal."),
    watchlists: Path | None = typer.Option(None, "--watchlists", help="Indice JSON de listas locales o 'auto'."),
    threshold: float | None = typer.Option(None, "--threshold", help="Umbral fuzzy de similitud (0.0 a 1.0)."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    format: str | None = typer.Option(None, "--format", help="Formato de error/recibo: json-min o json."),
) -> None:
    """Inicia un puente HTTP local loopback (0 red saliente, 0 PII en la nube) para webhooks/CRM."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    if not is_loopback_host(host):
        emit_error(
            "INVALID_INPUT",
            "Por privacidad (LFPDPPP / 0 PII fuera del perimetro), crm-serve solo escucha en loopback (127.0.0.1/localhost).",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
        )

    resolved_rp = _resolve_rp(rulepack, o, prof)
    resolved_stance: PolicyStance = stance or (prof.stance if prof is not None else "conservadora")
    resolved_threshold = threshold if threshold is not None else (prof.screening_threshold if prof is not None else 0.78)
    default_activity = (
        ROLE_DEFAULT_ACTIVITY.get(prof.entity_role, "compraventa_desarrollo")
        if prof is not None
        else "compraventa_desarrollo"
    )

    bundle_dir = get_bundle_dir(resolved_rp)
    rp = _load_rp_or_exit(bundle_dir, fmt=resolved_fmt)
    try:
        rp_meta = verify_rulepack_bundle(bundle_dir)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        emit_error("CORPUS_CORRUPT", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    wl_arg, auto_dest = _resolve_watchlists_args(watchlists, prof)
    try:
        wl_data = load_watchlist_bundle(bundle_dir, wl_arg, auto_path=auto_dest)
    except (OSError, ValueError) as exc:
        emit_error("INVALID_WATCHLIST", f"Watchlist invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    try:
        server = create_crm_http_server(
            host=host,
            port=port,
            rp=rp,
            watchlists=wl_data,
            stance=resolved_stance,
            threshold=resolved_threshold,
            checks_enabled=prof.checks_enabled if prof is not None else None,
            internal_alert_pct=prof.internal_alert_pct if prof is not None else 100,
            default_activity=default_activity,
            profile_name=prof.name if prof is not None else None,
            rulepack_meta=rp_meta,
        )
    except OSError as exc:
        emit_error("INVALID_INPUT", f"No se pudo abrir socket local: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    actual_host, actual_port = server.server_address[:2]
    startup = {
        "ok": True,
        "service": "glosador-crm-bridge",
        "listen": f"http://{actual_host}:{actual_port}",
        "profile": prof.name if prof is not None else None,
        "rulepack_version": rp.version,
        "loopback_only": True,
    }
    sys.stderr.write(json.dumps(startup, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@compliance_app.command(
    "check-nom247",
    short_help="Requisitos NOM-247/LFPC y evidence_sha256 local.",
    epilog=_epilog([
        "glosador compliance check-nom247 --input examples/nom247_apartado.json",
        "glosador compliance check-nom247 --input examples/nom247_apartado.json --fields ok,code,sev,calc",
    ]),
)
def cmd_check_nom247(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON Nom247Input de publicacion/apartado o '-'."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda dictamen completo en disco."),
) -> None:
    """Valida requisitos NOM-247-SE-2021/LFPC y genera evidence_sha256 local."""
    _run_compliance(
        input_path=input,
        model_cls=Nom247Input,
        evaluator=check_nom247,
        opts=_opts(ctx),
        fmt=format,
        fields=fields,
        out=out,
        rulepack_path=rulepack,
    )


@compliance_app.command(
    "check-privacidad",
    short_help="Cumplimiento LFPDPPP (aviso, consentimiento y ARCO).",
    epilog=_epilog([
        "glosador compliance check-privacidad --input examples/privacidad_kyc.json",
        "glosador compliance check-privacidad --input examples/privacidad_kyc.json --fields ok,code,sev,fund",
    ]),
)
def cmd_check_privacidad(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON PrivacidadInput o '-'."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda dictamen completo en disco."),
) -> None:
    """Valida cumplimiento LFPDPPP / RLFPDPPP (aviso, consentimiento expreso y ARCO)."""
    _run_compliance(
        input_path=input,
        model_cls=PrivacidadInput,
        evaluator=check_privacidad,
        opts=_opts(ctx),
        fmt=format,
        fields=fields,
        out=out,
        rulepack_path=rulepack,
    )


@compliance_app.command(
    "rulepack-verify",
    short_help="Verifica vigencia bitemporal y SHA-256 de corpus/.",
    epilog=_epilog([
        "glosador compliance rulepack-verify --fecha 2026-12-05",
        "glosador compliance rulepack-verify --rulepack ./mi-rulepack",
    ]),
)
def cmd_rulepack_verify(
    ctx: typer.Context,
    fecha: str | None = typer.Option(None, "--fecha", help="Fecha YYYY-MM-DD (default hoy)."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Directorio del Rulepack."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda reporte de integridad en disco."),
) -> None:
    """Verifica vigencia bitemporal y SHA-256 de todos los archivos del corpus/."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)

    eval_date: date | None = None
    if fecha:
        try:
            eval_date = date.fromisoformat(fecha)
        except ValueError:
            emit_error("INVALID_INPUT", f"Fecha invalida: {fecha}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    try:
        report = verify_rulepack_bundle(resolved_rp, fecha=eval_date)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": exc.version})
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        emit_error("CORPUS_CORRUPT", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    emit(report, exit_code=ExitCode.OK, fmt=resolved_fmt, fields=resolved_fields, out=resolved_out)


@sync_app.command(
    "lists",
    short_help="Descarga/copia corte de listas validando SHA-256.",
    epilog=_epilog([
        "glosador sync lists --source corte.json --sha256 <hash>",
        "glosador sync lists --source https://.../latest.json --dest ~/.glosador/watchlists/latest.json",
    ]),
)
def cmd_sync_lists(
    ctx: typer.Context,
    source: str = typer.Option(..., "--source", help="Ruta JSON local o URL HTTP/HTTPS de snapshot."),
    dest: Path | None = typer.Option(
        None, "--dest", help="Destino local (default ~/.glosador/watchlists/latest.json)."
    ),
    sha256: str = typer.Option("", "--sha256", help="SHA-256 esperado para verificar integridad."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo en disco."),
) -> None:
    """Descarga o copia un corte inmutable de listas validando JSON y SHA-256."""
    import hashlib

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_out = _pick(out, o.out)
    target_dest = dest or default_watchlists_path(prof.name if prof else None)

    if source.startswith(("http://", "https://")):
        import httpx

        try:
            resp = httpx.get(source, timeout=20.0)
            resp.raise_for_status()
            raw_bytes = resp.content
        except httpx.HTTPError as exc:
            emit_error("SOURCE_UNVERIFIABLE", f"Error descargando snapshot: {exc}", ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)
    else:
        src_path = Path(source)
        if not src_path.is_file():
            emit_error("INVALID_INPUT", f"Archivo no encontrado: {source}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)
        raw_bytes = src_path.read_bytes()

    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if sha256.strip() and actual_sha.lower() != sha256.strip().lower():
        emit_error(
            "SOURCE_UNVERIFIABLE",
            f"SHA-256 invalido: esperado {sha256.strip()}, obtenido {actual_sha}",
            ExitCode.SOURCE_UNVERIFIABLE,
            fmt=resolved_fmt,
        )

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        emit_error("INVALID_INPUT", f"Snapshot JSON invalido: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    if not isinstance(parsed, dict) or not isinstance(parsed.get("entries"), list):
        emit_error("INVALID_INPUT", "El snapshot debe incluir objeto con lista 'entries'.", ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    sv = parsed.get("schema_version")
    if sv is not None and sv != "glosador.watchlist_snapshot.v1":
        emit_error("INVALID_INPUT", f"schema_version no soportada: {sv}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    target_dest.parent.mkdir(parents=True, exist_ok=True)
    target_dest.write_bytes(raw_bytes)
    emit(
        {
            "ok": True,
            "profile": prof.name if prof else None,
            "version": str(parsed.get("version", "")),
            "entries_count": len(parsed["entries"]),
            "sha256": actual_sha,
            "saved": str(target_dest),
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=resolved_fields,
        out=resolved_out,
    )


@profile_app.command(
    "init",
    short_help="Crea un perfil local aislado sin secretos.",
    epilog=_epilog([
        "glosador profile init despacho_a --stance conservadora --watchlists-mode auto",
        "glosador profile init despacho_b --stance literal --api-key-env GLOSADOR_KEY_B --no-activate",
    ]),
)
def cmd_profile_init(
    ctx: typer.Context,
    name: str = typer.Argument("default", help="Nombre del perfil ([a-z0-9_-], max 32 chars)."),
    stance: PolicyStance = typer.Option("conservadora", "--stance", help="Postura por defecto: conservadora o literal."),
    default_format: str | None = typer.Option(None, "--default-format", help="Formato preferido: json-min o json."),
    rulepack_path: str | None = typer.Option(None, "--rulepack-path", help="Ruta alternativa a Rulepack local."),
    watchlists_mode: str = typer.Option("demo", "--watchlists-mode", help="Origen por defecto: demo o auto."),
    api_key_env: str = typer.Option("GLOSADOR_API_KEY", "--api-key-env", help="Nombre de variable env (nunca el secreto)."),
    mcp_url: str = typer.Option(DEFAULT_MCP_URL, "--mcp-url", help="Endpoint MCP remoto para ley/dof."),
    activate: bool = typer.Option(True, "--activate/--no-activate", help="Marca este perfil como activo en active.json."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Permite sobrescribir un perfil existente."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
) -> None:
    """Inicializa una carpeta aislada para un usuario o despacho en GLOSADOR_HOME."""
    o = _opts(ctx)
    resolved_fmt = _pick(format, o.fmt)
    try:
        prof = UserProfile(
            name=name,
            stance=stance,
            default_format=default_format,  # type: ignore[arg-type]
            rulepack_path=rulepack_path,
            watchlists_mode=watchlists_mode,  # type: ignore[arg-type]
            mcp_url=mcp_url,
            api_key_env=api_key_env,
        )
        cfg_path = save_profile(prof, activate=activate, overwrite=overwrite)
    except FileExistsError as exc:
        emit_error("PROFILE_EXISTS", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    except (ValueError, ValidationError, OSError) as exc:
        emit_error("INVALID_PROFILE", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    summary = profile_summary_dict(prof, active_name=get_active_profile_name())
    emit(
        {
            "ok": True,
            "profile": prof.name,
            "active": summary["active"],
            "path": str(cfg_path),
            "watchlists_path": summary["watchlists_path"],
            "stance": prof.stance,
            "watchlists_mode": prof.watchlists_mode,
            "api_key_env": prof.api_key_env,
            "api_key_configured": summary["api_key_configured"],
            "api_key_source": summary["api_key_source"],
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@profile_app.command(
    "list",
    short_help="Lista perfiles locales e indica el activo.",
    epilog=_epilog([
        "glosador profile list",
        "glosador profile list --format json",
    ]),
)
def cmd_profile_list(
    ctx: typer.Context,
    limit: int | None = typer.Option(None, "--limit", help="Maximo de perfiles devueltos."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda listado en disco."),
) -> None:
    """Lista los perfiles creados en GLOSADOR_HOME y el perfil activo."""
    o = _opts(ctx)
    resolved_fmt = _pick(format, o.fmt)
    home = get_glosador_home()
    try:
        active_name = get_active_profile_name(home)
        names = list_profiles(home)
        items = [profile_summary_dict(load_profile(nm, home), active_name=active_name, home=home) for nm in names]
    except (FileNotFoundError, ValueError, ValidationError, OSError) as exc:
        emit_error("INVALID_PROFILE", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    emit(
        {
            "ok": True,
            "home": str(home),
            "active_profile": active_name,
            "total": len(items),
            "items": items,
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        limit=_pick(limit, o.limit),
        out=_pick(out, o.out),
    )


@profile_app.command(
    "show",
    short_help="Muestra configuracion no secreta de un perfil.",
    epilog=_epilog([
        "glosador profile show",
        "glosador profile show despacho_a --format json",
    ]),
)
def cmd_profile_show(
    ctx: typer.Context,
    name: str | None = typer.Argument(None, help="Perfil a consultar (default activo o zero-config)."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda configuracion en disco."),
) -> None:
    """Muestra un perfil local o el estado zero-config sin imprimir secretos."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    home = get_glosador_home()
    prof, _ = _resolve_profile_or_exit(o, explicit=name, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    if prof is None:
        configured, source = check_api_key_configured("GLOSADOR_API_KEY")
        payload: dict[str, Any] = {
            "ok": True,
            "mode": "zero-config",
            "home": str(home),
            "active_profile": None,
            "watchlists_path": str(default_watchlists_path(None, home)),
            "api_key_env": "GLOSADOR_API_KEY",
            "api_key_configured": configured,
            "api_key_source": source,
        }
    else:
        try:
            active_name = get_active_profile_name(home)
        except (ValueError, OSError):
            active_name = None
        payload = {
            "ok": True,
            "mode": "profile",
            "home": str(home),
            **profile_summary_dict(prof, active_name=active_name, home=home),
        }

    emit(
        payload,
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@profile_app.command(
    "use",
    short_help="Cambia el perfil activo por defecto.",
    epilog=_epilog([
        "glosador profile use despacho_a",
    ]),
)
def cmd_profile_use(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Nombre del perfil existente a activar."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo en disco."),
) -> None:
    """Marca un perfil existente como activo en GLOSADOR_HOME/active.json."""
    o = _opts(ctx)
    resolved_fmt = _pick(format, o.fmt)
    try:
        pointer = set_active_profile_name(name)
        prof = load_profile(name)
    except (FileNotFoundError, ValueError, ValidationError, OSError) as exc:
        emit_error("INVALID_PROFILE", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    emit(
        {
            "ok": True,
            "active_profile": prof.name,
            "active_pointer": str(pointer),
            "watchlists_path": str(default_watchlists_path(prof.name)),
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@profile_app.command(
    "import",
    short_help="Importa rulepack JSON exportado desde WebApp.",
    epilog=_epilog([
        "glosador profile import examples/user_rulepack_inmobiliario.json",
        "glosador profile import desarrolladora_norte.rulepack.json --overwrite",
    ]),
)
def cmd_profile_import(
    ctx: typer.Context,
    file_path: Path = typer.Argument(..., help="Archivo JSON glosador.user_rulepack.v1 exportado de Glosador."),
    activate: bool = typer.Option(True, "--activate/--no-activate", help="Marca el perfil importado como activo."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Reemplaza el perfil local si ya existe."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
) -> None:
    """Valida e importa un rulepack inmobiliario personalizado por usuario (sin secretos)."""
    o = _opts(ctx)
    resolved_fmt = _pick(format, o.fmt)
    if not file_path.is_file():
        emit_error("INVALID_INPUT", f"Archivo no encontrado: {file_path}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    try:
        prof, cfg_path = import_user_rulepack_file(file_path, overwrite=overwrite, activate=activate)
    except ValueError as exc:
        msg = str(exc)
        if "SHA256_MISMATCH" in msg:
            emit_error("SOURCE_UNVERIFIABLE", msg, ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)
        emit_error("INVALID_PROFILE", msg, ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    except FileExistsError as exc:
        emit_error("PROFILE_EXISTS", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)
    except (ValidationError, OSError) as exc:
        emit_error("INVALID_PROFILE", str(exc), ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    summary = profile_summary_dict(prof, active_name=get_active_profile_name())
    emit(
        {
            "ok": True,
            "profile": prof.name,
            "display_name": prof.display_name,
            "entity_role": prof.entity_role,
            "crm_source": prof.crm_source,
            "stance": prof.stance,
            "internal_alert_pct": prof.internal_alert_pct,
            "checks_enabled": list(prof.checks_enabled),
            "active": summary["active"],
            "path": str(cfg_path),
            "next_verify": f"glosador compliance rulepack-verify --profile {prof.name}",
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@app.command(
    "doctor",
    short_help="Diagnostico local de entorno, perfil y Rulepack.",
    epilog=_epilog([
        "glosador doctor",
        "glosador doctor --fecha 2026-12-05 --format json",
        "glosador doctor --profile despacho_a",
    ]),
)
def cmd_doctor(
    ctx: typer.Context,
    fecha: str | None = typer.Option(None, "--fecha", help="Fecha YYYY-MM-DD para validar vigencia (default hoy)."),
    profile: str | None = typer.Option(None, "--profile", help="Perfil local especifico a diagnosticar."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Directorio o archivo Rulepack."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda diagnostico completo en disco."),
) -> None:
    """Diagnostica en local entorno, perfil activo, Rulepack, watchlists y API key (0 red, 0 PII)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, pdir = _resolve_profile_or_exit(o, explicit=profile, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_rp = _resolve_rp(rulepack, o, prof)
    home = get_glosador_home()

    eval_date: date | None = None
    if fecha:
        try:
            eval_date = date.fromisoformat(fecha)
        except ValueError:
            emit_error("INVALID_INPUT", f"Fecha invalida: {fecha}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    try:
        rp_report = verify_rulepack_bundle(resolved_rp, fecha=eval_date)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": exc.version})
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        emit_error("CORPUS_CORRUPT", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    bundle_dir = get_bundle_dir(resolved_rp)
    synced_path = default_watchlists_path(prof.name if prof else None, home)
    synced_exists = synced_path.is_file()
    wl_mode = prof.watchlists_mode if prof else "auto"
    use_synced = synced_exists and (prof is None or prof.watchlists_mode == "auto")
    try:
        wl_data = load_watchlist_bundle(
            bundle_dir,
            Path("auto") if use_synced else None,
            auto_path=synced_path,
        )
    except (OSError, ValueError) as exc:
        emit_error("INVALID_WATCHLIST", f"Watchlist invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    from glosador_cli.auth import load_oauth_session, session_status_dict

    effective_wl_source = (
        ("profile_synced" if prof is not None else "global_synced") if use_synced else "demo"
    )
    api_key_env = prof.api_key_env if prof else "GLOSADOR_API_KEY"
    mcp_url = prof.mcp_url if prof else DEFAULT_MCP_URL
    configured, key_source = check_api_key_configured(api_key_env)
    prof_key = prof.name if prof is not None else None
    try:
        oauth_sess = load_oauth_session(prof_key)
    except Exception:
        oauth_sess = None
    oauth_info = session_status_dict(oauth_sess, profile_name=prof_key)
    auth_ready = configured or bool(oauth_info["logged_in"] and (not oauth_info["expired"] or oauth_info["has_refresh_token"]))

    warnings: list[str] = []
    if not synced_exists:
        warnings.append(
            "Sin corte sincronizado en watchlists: usando demo_watchlists.json (ejecuta 'glosador sync lists')."
        )
    elif prof is not None and prof.watchlists_mode != "auto":
        warnings.append(
            "Existe corte sincronizado local, pero watchlists_mode='demo' en el perfil."
        )
    if not auth_ready:
        warnings.append(
            f"Sin {api_key_env} ni sesion OAuth activa: 'ley'/'dof'/'juris' devolveran AUTH_ERROR (exit 5); ejecuta 'glosador auth login' o exporta la llave."
        )

    payload = {
        "ok": True,
        "cli_version": __version__,
        "python_version": sys.version.split()[0],
        "home": str(home),
        "mode": "profile" if prof is not None else "zero-config",
        "active_profile": prof.name if prof is not None else None,
        "profile_dir": str(pdir) if pdir is not None else None,
        "rulepack": rp_report,
        "watchlists": {
            "mode": wl_mode,
            "effective_source": effective_wl_source,
            "synced_path": str(synced_path),
            "synced_exists": synced_exists,
            "version": str(wl_data.get("version", "")),
            "entries_count": len(wl_data.get("entries", [])),
        },
        "cloud": {
            "mcp_url": mcp_url,
            "api_key_env": api_key_env,
            "api_key_configured": configured,
            "api_key_source": key_source,
            "oauth_session": oauth_info,
            "auth_ready": auth_ready,
        },
        "network_touched": False,
        "warnings": warnings,
    }
    emit(
        payload,
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


_SKILL_TARGET_SUBDIRS: dict[str, Path] = {
    "agents": Path(".agents") / "skills" / "glosador-cli" / "SKILL.md",
    "claude": Path(".claude") / "skills" / "glosador-cli" / "SKILL.md",
    "codex": Path(".codex") / "skills" / "glosador-cli" / "SKILL.md",
    "cursor": Path(".cursor") / "skills" / "glosador-cli" / "SKILL.md",
}


def _find_skill_source() -> Path:
    pkg_skill = Path(__file__).resolve().parent / "SKILL.md"
    if pkg_skill.is_file():
        return pkg_skill
    repo_skill = Path(__file__).resolve().parents[2] / "SKILL.md"
    if repo_skill.is_file():
        return repo_skill
    raise FileNotFoundError("No se encontro SKILL.md en el paquete ni en el repositorio.")


@app.command(
    "install-skill",
    short_help="Instala SKILL.md para agentes locales.",
    epilog=_epilog([
        "glosador install-skill",
        "glosador install-skill --target claude --overwrite",
        "glosador install-skill --print",
    ]),
)
def cmd_install_skill(
    ctx: typer.Context,
    target: str = typer.Option(
        "agents", "--target", help="Destino predefinido: agents, claude, codex o cursor."
    ),
    dest: Path | None = typer.Option(
        None, "--dest", help="Ruta alternativa (archivo .md o carpeta destino)."
    ),
    overwrite: bool = typer.Option(False, "--overwrite", help="Reemplaza SKILL.md si ya existe."),
    print_only: bool = typer.Option(False, "--print", help="Imprime SKILL.md sin escribir archivos."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
) -> None:
    """Copia SKILL.md a tu carpeta local de skills para que agentes descubran `glosador` (0 red)."""
    import shutil

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)

    try:
        src_path = _find_skill_source()
        skill_text = src_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        emit_error("SOURCE_UNVERIFIABLE", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    if print_only:
        click.echo(skill_text, nl=False)
        raise typer.Exit(code=int(ExitCode.OK))

    clean_target = target.strip().lower()
    if dest is not None:
        target_path = dest if dest.suffix.lower() == ".md" else (dest / "SKILL.md")
        target_label = "custom"
    else:
        rel = _SKILL_TARGET_SUBDIRS.get(clean_target)
        if rel is None:
            emit_error(
                "INVALID_INPUT",
                f"target invalido: {target}. Usa: {', '.join(_SKILL_TARGET_SUBDIRS)}",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        target_path = Path.home() / rel
        target_label = clean_target

    if target_path.exists() and not overwrite:
        emit_error(
            "SKILL_EXISTS",
            f"Ya existe {target_path} (usa --overwrite para reemplazar).",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
        )

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        raw_bytes = skill_text.encode("utf-8")
        target_path.write_bytes(raw_bytes)
    except OSError as exc:
        emit_error("INVALID_INPUT", f"No se pudo escribir SKILL.md: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    in_path = bool(shutil.which("glosador"))
    hint = (
        "Listo: el ejecutable 'glosador' ya esta disponible en PATH."
        if in_path
        else "Instala 'glosador' en PATH con: uv tool install . (o pipx install .)"
    )
    emit(
        {
            "ok": True,
            "target": target_label,
            "path": str(target_path),
            "bytes": len(raw_bytes),
            "executable_in_path": in_path,
            "hint": hint,
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@auth_app.command(
    "login",
    short_help="Inicia sesion OAuth 2.1 abriendo navegador.",
    epilog=_epilog([
        "glosador auth login",
        "glosador auth login --write --profile despacho_a",
        "glosador auth login --no-browser",
    ]),
)
def cmd_auth_login(
    ctx: typer.Context,
    issuer: str = typer.Option("https://glosador.com.mx", "--issuer", help="URL base del servidor OAuth Glosador."),
    write: bool = typer.Option(False, "--write", help="Solicita scope mcp.write ademas de mcp.read."),
    client_id: str | None = typer.Option(None, "--client-id", help="Client ID OAuth opcional (si omites usa DCR)."),
    no_browser: bool = typer.Option(False, "--no-browser", help="No abrir navegador automaticamente; muestra URL."),
    timeout: float = typer.Option(180.0, "--timeout", help="Segundos maximo esperando autorizacion."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
) -> None:
    """Inicia sesion OAuth 2.1 (PKCE S256 + callback local) y guarda sesion fuera de profile.json."""
    from glosador_cli.auth import (
        DEFAULT_OAUTH_SCOPE,
        WRITE_OAUTH_SCOPE,
        run_loopback_login,
        save_oauth_session,
        session_status_dict,
    )

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    scope = WRITE_OAUTH_SCOPE if write else DEFAULT_OAUTH_SCOPE
    prof_key = prof.name if prof is not None else None

    def _announce(url: str) -> None:
        click.echo(f"Autoriza Glosador CLI en tu navegador:\n{url}", err=True)

    try:
        sess = run_loopback_login(
            issuer=issuer,
            scope=scope,
            client_id=client_id,
            open_browser=not no_browser,
            timeout=timeout,
            on_auth_url=_announce,
        )
        saved_path = save_oauth_session(sess, profile_name=prof_key)
    except (ValueError, PermissionError) as exc:
        emit_error("AUTH_ERROR", str(exc), ExitCode.AUTH_ERROR, fmt=resolved_fmt)
    except (TimeoutError, RuntimeError, OSError) as exc:
        emit_error("SOURCE_UNVERIFIABLE", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=resolved_fmt)

    info = session_status_dict(sess, profile_name=prof_key)
    emit(
        {"ok": True, "profile": prof_key or "default", "saved": str(saved_path), **info},
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@auth_app.command(
    "status",
    short_help="Muestra estado OAuth y API key sin secretos.",
    epilog=_epilog([
        "glosador auth status",
        "glosador --profile despacho_a auth status --format text",
    ]),
)
def cmd_auth_status(
    ctx: typer.Context,
    format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda estado en disco."),
) -> None:
    """Consulta sesion OAuth local y disponibilidad de API key sin red ni secretos."""
    from glosador_cli.auth import load_oauth_session, session_status_dict

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    prof_key = prof.name if prof is not None else None
    api_key_env = prof.api_key_env if prof is not None else "GLOSADOR_API_KEY"
    configured, key_source = check_api_key_configured(api_key_env)
    try:
        sess = load_oauth_session(prof_key)
    except Exception:
        sess = None
    info = session_status_dict(sess, profile_name=prof_key)
    emit(
        {
            "ok": True,
            "profile": prof_key or "default",
            "api_key_env": api_key_env,
            "api_key_configured": configured,
            "api_key_source": key_source,
            **info,
        },
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@auth_app.command(
    "logout",
    short_help="Revoca sesion OAuth y borra token local.",
    epilog=_epilog([
        "glosador auth logout",
        "glosador --profile despacho_a auth logout",
    ]),
)
def cmd_auth_logout(
    ctx: typer.Context,
    format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda recibo en disco."),
) -> None:
    """Revoca la sesion OAuth (si existe) y elimina el archivo local de tokens."""
    from glosador_cli.auth import delete_oauth_session, load_oauth_session, revoke_oauth_session

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    prof_key = prof.name if prof is not None else None
    revoked = False
    try:
        sess = load_oauth_session(prof_key)
        if sess is not None:
            revoked = revoke_oauth_session(sess)
    except Exception:
        pass
    deleted = delete_oauth_session(prof_key)
    emit(
        {"ok": True, "profile": prof_key or "default", "revoked_remote": revoked, "deleted_local": deleted},
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


_EXIT_CODES_DOC = {
    "0": "limpio",
    "2": "alerta_o_bloqueo_normativo",
    "3": "entrada_invalida",
    "4": "rulepack_vencido",
    "5": "auth_o_plan",
    "6": "fuente_no_verificable",
}


def _command_schemas() -> dict[str, dict[str, Any]]:
    dictamen_schema = Dictamen.model_json_schema()
    return {
        "doctor": {
            "cmd": "doctor",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "fecha": {"type": "string"},
                    "profile": {"type": "string"},
                    "rulepack": {"type": "string"},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "profile init": {
            "cmd": "profile init",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "default": "default"},
                    "stance": {"type": "string", "enum": ["conservadora", "literal"]},
                    "default_format": {"type": "string", "enum": ["json-min", "json"]},
                    "rulepack_path": {"type": "string"},
                    "watchlists_mode": {"type": "string", "enum": ["demo", "auto"]},
                    "api_key_env": {"type": "string", "default": "GLOSADOR_API_KEY"},
                    "mcp_url": {"type": "string"},
                    "activate": {"type": "boolean", "default": True},
                    "overwrite": {"type": "boolean", "default": False},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "profile list": {
            "cmd": "profile list",
            "local_only": True,
            "input_schema": {"type": "object", "properties": {}},
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "profile show": {
            "cmd": "profile show",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "profile use": {
            "cmd": "profile use",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "profile import": {
            "cmd": "profile import",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "overwrite": {"type": "boolean", "default": False},
                    "activate": {"type": "boolean", "default": True},
                },
                "required": ["file_path"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-tx": {
            "cmd": "compliance check-tx",
            "local_only": True,
            "input_schema": TxInput.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-fiscal": {
            "cmd": "compliance check-fiscal",
            "local_only": True,
            "input_schema": FiscalInput.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-screen": {
            "cmd": "compliance check-screen",
            "local_only": True,
            "input_schema": ScreenTarget.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-bc": {
            "cmd": "compliance check-bc",
            "local_only": True,
            "input_schema": BcInput.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-crm": {
            "cmd": "compliance check-crm",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "clientes": {"type": "array"},
                    "crm_format": {"type": "string", "enum": list(CRM_FORMATS), "default": "auto"},
                    "stance": {"type": "string", "enum": ["conservadora", "literal"]},
                },
                "required": ["clientes"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance crm-serve": {
            "cmd": "compliance crm-serve",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "host": {"type": "string", "default": "127.0.0.1"},
                    "port": {"type": "integer", "default": 8765},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-nom247": {
            "cmd": "compliance check-nom247",
            "local_only": True,
            "input_schema": Nom247Input.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance check-privacidad": {
            "cmd": "compliance check-privacidad",
            "local_only": True,
            "input_schema": PrivacidadInput.model_json_schema(),
            "output_schema": dictamen_schema,
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance rulepack-verify": {
            "cmd": "compliance rulepack-verify",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "fecha": {"type": "string"},
                    "rulepack": {"type": "string"},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "sync lists": {
            "cmd": "sync lists",
            "local_only": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "dest": {"type": "string"},
                    "sha256": {"type": "string"},
                },
                "required": ["source"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "compliance cite": {
            "cmd": "compliance cite",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "list": {"type": "boolean", "default": False},
                },
            },
            "output_schema": {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean"},
                    "rp": {"type": "string"},
                    "ref": {"type": "string"},
                    "sha256": {"type": "string"},
                    "txt": {"type": "string"},
                },
            },
            "exit_codes": _EXIT_CODES_DOC,
        },
        "auth login": {
            "cmd": "auth login",
            "local_only": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "issuer": {"type": "string", "default": "https://glosador.com.mx"},
                    "write": {"type": "boolean", "default": False},
                    "client_id": {"type": "string"},
                    "no_browser": {"type": "boolean", "default": False},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "auth status": {
            "cmd": "auth status",
            "local_only": True,
            "input_schema": {"type": "object", "properties": {}},
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "auth logout": {
            "cmd": "auth logout",
            "local_only": False,
            "input_schema": {"type": "object", "properties": {}},
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        "install-skill": {
            "cmd": "install-skill",
            "local_only": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "enum": ["agents", "claude", "codex", "cursor"], "default": "agents"},
                    "dest": {"type": "string"},
                    "overwrite": {"type": "boolean", "default": False},
                    "print": {"type": "boolean", "default": False},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
        **mcp_command_schemas(_EXIT_CODES_DOC),
    }


@app.command(
    "schema",
    short_help="Imprime el JSON Schema de un comando (progresivo).",
    epilog=_epilog([
        "glosador schema",
        "glosador schema compliance check-tx",
        "glosador schema compliance check-nom247 --format json",
    ]),
)
def cmd_schema(
    ctx: typer.Context,
    cmd: list[str] = typer.Argument(None, help="Comando a inspeccionar (ej. compliance check-tx)."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda esquema completo en disco."),
) -> None:
    """Devuelve solo el JSON Schema del comando solicitado (descubrimiento progresivo)."""
    o = _opts(ctx)
    resolved_fmt = _pick(format, o.fmt)
    schemas = _command_schemas()

    if not cmd:
        emit(
            {"ok": True, "commands": list(schemas.keys())},
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=_pick(fields, o.fields),
            out=_pick(out, o.out),
        )

    key = " ".join(part.strip() for part in cmd if part.strip())
    if key not in schemas:
        emit_error(
            "UNKNOWN_COMMAND",
            f"Comando desconocido: {key}. Disponibles: {', '.join(schemas.keys())}",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
        )

    emit(
        {"ok": True, **schemas[key]},
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
