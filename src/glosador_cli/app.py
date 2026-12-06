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
from glosador_cli.profiles import (
    DEFAULT_MCP_URL,
    UserProfile,
    check_api_key_configured,
    default_watchlists_path,
    get_active_profile_name,
    get_glosador_home,
    list_profiles,
    load_profile,
    profile_summary_dict,
    resolve_active_profile,
    save_profile,
    set_active_profile_name,
)
from lex_core.beneficial_owner import check_bc
from lex_core.compliance import check_fiscal, check_tx
from lex_core.crm_audit import evaluate_crm_batch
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
        "CLI compacto de Glosador para agentes de IA y compliance local.\n\n"
        "Fuera de TTY emite JSON en una linea (--format json-min) sin codigos ANSI. "
        "El vertical `compliance` corre 100% en local sin red ni envio de PII."
    ),
    epilog=_epilog([
        "glosador doctor",
        "glosador schema",
        "glosador profile init despacho_a --watchlists-mode auto",
        "glosador compliance check-tx --input examples/tx_apartado.json",
        "glosador ley leer lfpiorpi --art 32 --fraccion I",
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
ley_app = typer.Typer(
    help="Consulta abierta de leyes vigentes en Glosador (requiere GLOSADOR_API_KEY).",
    epilog=_epilog([
        'glosador ley buscar "LFPIORPI" --limit 5',
        "glosador ley leer lfpiorpi --art 32 --fraccion I",
    ]),
    **_TYPER_KW,
)
dof_app = typer.Typer(
    help="Consulta abierta del Diario Oficial de la Federacion (requiere GLOSADOR_API_KEY).",
    epilog=_epilog([
        'glosador dof consultar "UMA 2026" --limit 2',
        "glosador dof consultar --fecha 2026-08-07 --entidad SHCP",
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

app.add_typer(profile_app, name="profile", short_help="Perfiles locales aislados por usuario.")
app.add_typer(ley_app, name="ley", short_help="Consulta abierta de leyes (requiere API key).")
app.add_typer(dof_app, name="dof", short_help="Consulta abierta del DOF (requiere API key).")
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
        None, "--format", help="Formato de salida: json-min o json (default json-min no-TTY)."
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
) -> None:
    ctx.obj = _GlobalOpts(
        fmt=format, fields=fields, limit=limit, out=out, rulepack=rulepack, profile=profile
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


@compliance_app.callback(invoke_without_command=True)
def _compliance_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


@sync_app.callback(invoke_without_command=True)
def _sync_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


@ley_app.callback(invoke_without_command=True)
def _ley_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


@dof_app.callback(invoke_without_command=True)
def _dof_callback(ctx: typer.Context) -> None:
    _group_help_if_empty(ctx)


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
        "glosador compliance check-crm --input examples/crm_clientes_dificiles.json --fields ok,total,blocked,warnings,clean",
    ]),
)
def cmd_check_crm(
    ctx: typer.Context,
    input: str = typer.Option(..., "--input", help="JSON CRM con arreglo 'clientes' o '-'."),
    stance: PolicyStance | None = typer.Option(
        None, "--stance", help="Postura: conservadora o literal (default perfil o conservadora)."
    ),
    watchlists: Path | None = typer.Option(
        None, "--watchlists", help="Indice JSON de listas locales o 'auto'."
    ),
    threshold: float = typer.Option(0.78, "--threshold", help="Umbral fuzzy de similitud (0.0 a 1.0)."),
    rulepack: Path | None = typer.Option(None, "--rulepack", help="Rulepack local."),
    limit: int | None = typer.Option(None, "--limit", help="Maximo de clientes devueltos."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda auditoria completa en disco."),
) -> None:
    """Audita un lote CRM completo (PLD + Fiscal + Listas + BC) con Semaforo Opaco (Art. 38)."""
    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_fields = _pick(fields, o.fields)
    resolved_limit = _pick(limit, o.limit)
    resolved_out = _pick(out, o.out)
    resolved_rp = _resolve_rp(rulepack, o, prof)
    resolved_stance: PolicyStance = stance or (prof.stance if prof is not None else "conservadora")

    bundle_dir = get_bundle_dir(resolved_rp)
    rp = _load_rp_or_exit(bundle_dir, fmt=resolved_fmt)
    wl_arg, auto_dest = _resolve_watchlists_args(watchlists, prof)
    try:
        wl_data = load_watchlist_bundle(bundle_dir, wl_arg, auto_path=auto_dest)
    except (OSError, ValueError) as exc:
        emit_error("INVALID_WATCHLIST", f"Watchlist invalida: {exc}", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    raw_data = _read_json_input(input, fmt=resolved_fmt)
    if not isinstance(raw_data.get("clientes"), list):
        emit_error("INVALID_INPUT", "Se requiere un arreglo 'clientes' en el JSON.", ExitCode.INVALID_INPUT, fmt=resolved_fmt)

    try:
        payload = evaluate_crm_batch(raw_data, rp, wl_data, stance=resolved_stance, threshold=threshold)
    except RulepackStaleError as exc:
        emit_error("RULEPACK_STALE", str(exc), ExitCode.RULEPACK_STALE, fmt=resolved_fmt, extra={"rp": rp.version})
    except (KeyError, TypeError, ValidationError) as exc:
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


def _call_glosador_mcp(
    tool: str,
    args: dict[str, Any],
    normalizer: Any,
    fmt: str | None,
    *,
    endpoint: str | None = None,
    api_key_env: str = "GLOSADOR_API_KEY",
) -> dict[str, Any]:
    # Importacion diferida para que `compliance`, `profile` y `doctor` nunca carguen `httpx`.
    from glosador_cli.mcp_client import AuthError, GlosadorMcpClient, SourceUnverifiableError

    try:
        with GlosadorMcpClient(endpoint=endpoint, api_key_env=api_key_env) as client:
            raw = client.call_tool(tool, args)
        return normalizer(raw)
    except AuthError as exc:
        emit_error("AUTH_ERROR", str(exc), ExitCode.AUTH_ERROR, fmt=fmt)
    except SourceUnverifiableError as exc:
        emit_error("SOURCE_UNVERIFIABLE", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=fmt)


@ley_app.command(
    "buscar",
    short_help="Busca leyes, reglamentos y NOM en Glosador.",
    epilog=_epilog([
        'glosador ley buscar "LFPIORPI" --limit 2',
        'glosador ley buscar "desarrollo urbano" --jurisdiccion Estatal --entidad Jalisco',
    ]),
)
def cmd_ley_buscar(
    ctx: typer.Context,
    query: str = typer.Argument(..., help="Sigla, nombre de ley o concepto juridico."),
    doc: str = typer.Option("", "--doc", help="Acota la busqueda a un documento especifico."),
    materia: str = typer.Option("", "--materia", help="Materia tematica (ej. fiscal, laboral)."),
    jurisdiccion: str = typer.Option("", "--jurisdiccion", help="Federal o Estatal."),
    entidad: str = typer.Option("", "--entidad", help="Entidad federativa si aplica."),
    limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados (default 5, max 15)."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
) -> None:
    """Busca instrumentos legislativos en el corpus vivo de Glosador."""
    from glosador_cli.mcp_client import normalize_ley_buscar

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_limit = _pick(limit, o.limit, 5)
    payload = _call_glosador_mcp(
        "ley_buscar",
        {
            "query": query,
            "documento": doc,
            "materia": materia,
            "jurisdiccion": jurisdiccion,
            "entidad": entidad,
            "max_resultados": min(max(int(resolved_limit), 1), 15),
        },
        normalize_ley_buscar,
        resolved_fmt,
        endpoint=prof.mcp_url if prof else None,
        api_key_env=prof.api_key_env if prof else "GLOSADOR_API_KEY",
    )
    emit(
        payload,
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        limit=resolved_limit,
        out=_pick(out, o.out),
    )


@ley_app.command(
    "leer",
    short_help="Lee un articulo citable exacto en Glosador.",
    epilog=_epilog([
        "glosador ley leer lfpiorpi --art 32 --fraccion I",
        "glosador ley leer cff --art 69-B --fields doc,art,dof,url",
    ]),
)
def cmd_ley_leer(
    ctx: typer.Context,
    doc_id: str = typer.Argument(..., help="Identificador del instrumento (ej. lfpiorpi, cff)."),
    art: str = typer.Option(..., "--art", help="Articulo o transitorio a leer (requerido)."),
    fraccion: str = typer.Option("", "--fraccion", help="Fraccion opcional (ej. I, V Bis)."),
    inciso: str = typer.Option("", "--inciso", help="Inciso opcional (ej. a)."),
    apartado: str = typer.Option("", "--apartado", help="Apartado opcional (ej. A)."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
) -> None:
    """Lee un articulo citable exacto en Glosador (consulta abierta fuera de corpus/)."""
    from glosador_cli.mcp_client import normalize_ley_leer

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    payload = _call_glosador_mcp(
        "ley_leer",
        {
            "documento": doc_id,
            "articulo": art,
            "fraccion": fraccion,
            "inciso": inciso,
            "apartado": apartado,
        },
        normalize_ley_leer,
        resolved_fmt,
        endpoint=prof.mcp_url if prof else None,
        api_key_env=prof.api_key_env if prof else "GLOSADOR_API_KEY",
    )
    emit(
        payload,
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        out=_pick(out, o.out),
    )


@dof_app.command(
    "consultar",
    short_help="Consulta publicaciones en el Diario Oficial.",
    epilog=_epilog([
        'glosador dof consultar "UMA 2026" --limit 2',
        "glosador dof consultar --fecha 2026-08-07 --entidad SHCP",
        "glosador dof consultar --pub-id gJ2kbEkqt5vBvmBiebg --completo",
    ]),
)
def cmd_dof_consultar(
    ctx: typer.Context,
    query: str = typer.Argument("", help="Texto o instrumento a buscar (o usa --fecha/--pub-id)."),
    fecha: str = typer.Option("", "--fecha", help="Fecha: YYYY, YYYY-MM, YYYY-MM-DD o A..B."),
    tipo: str = typer.Option("", "--tipo", help="Tipo de publicacion (Decreto, Acuerdo, etc.)."),
    entidad: str = typer.Option("", "--entidad", help="Dependencia o entidad emisora (ej. SHCP)."),
    pub_id: str = typer.Option("", "--pub-id", help="ID de publicacion DOF exacta."),
    completo: bool = typer.Option(False, "--completo", help="Solicita contenido integro."),
    limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados (default 5, max 15)."),
    format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
    fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
    out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
) -> None:
    """Consulta publicaciones en el Diario Oficial de la Federacion."""
    from glosador_cli.mcp_client import normalize_dof_consultar

    o = _opts(ctx)
    pre_fmt = _pick(format, o.fmt)
    prof, _ = _resolve_profile_or_exit(o, fmt=pre_fmt)
    resolved_fmt = _resolve_fmt(format, o, prof)
    resolved_limit = _pick(limit, o.limit, 5)
    if not (query.strip() or fecha.strip() or pub_id.strip()):
        emit_error(
            "INVALID_INPUT",
            "Proporciona query, --fecha o --pub-id para consultar el DOF.",
            ExitCode.INVALID_INPUT,
            fmt=resolved_fmt,
        )
    args: dict[str, Any] = {
        "query": query,
        "fecha": fecha,
        "tipo": tipo,
        "entidad": entidad,
        "publicacion_id": pub_id,
        "max_resultados": min(max(int(resolved_limit), 1), 15),
    }
    if completo:
        args["contenido"] = "completo"

    payload = _call_glosador_mcp(
        "dof_consultar",
        args,
        normalize_dof_consultar,
        resolved_fmt,
        endpoint=prof.mcp_url if prof else None,
        api_key_env=prof.api_key_env if prof else "GLOSADOR_API_KEY",
    )
    emit(
        payload,
        exit_code=ExitCode.OK,
        fmt=resolved_fmt,
        fields=_pick(fields, o.fields),
        limit=resolved_limit,
        out=_pick(out, o.out),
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

    effective_wl_source = (
        ("profile_synced" if prof is not None else "global_synced") if use_synced else "demo"
    )
    api_key_env = prof.api_key_env if prof else "GLOSADOR_API_KEY"
    mcp_url = prof.mcp_url if prof else DEFAULT_MCP_URL
    configured, key_source = check_api_key_configured(api_key_env)

    warnings: list[str] = []
    if not synced_exists:
        warnings.append(
            "Sin corte sincronizado en watchlists: usando demo_watchlists.json (ejecuta 'glosador sync lists')."
        )
    elif prof is not None and prof.watchlists_mode != "auto":
        warnings.append(
            "Existe corte sincronizado local, pero watchlists_mode='demo' en el perfil."
        )
    if not configured:
        warnings.append(
            f"Variable {api_key_env} no configurada: 'ley' y 'dof' devolveran AUTH_ERROR (exit 5); 'compliance' opera 100% offline."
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
                    "stance": {"type": "string", "enum": ["conservadora", "literal"]},
                },
                "required": ["clientes"],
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
        "ley buscar": {
            "cmd": "ley buscar",
            "local_only": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "doc": {"type": "string"},
                    "materia": {"type": "string"},
                    "jurisdiccion": {"type": "string"},
                    "entidad": {"type": "string"},
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["query"],
            },
            "output_schema": {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean"},
                    "total": {"type": "integer"},
                    "items": {"type": "array"},
                },
            },
            "exit_codes": _EXIT_CODES_DOC,
        },
        "ley leer": {
            "cmd": "ley leer",
            "local_only": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "doc_id": {"type": "string"},
                    "art": {"type": "string"},
                    "fraccion": {"type": "string"},
                    "inciso": {"type": "string"},
                    "apartado": {"type": "string"},
                },
                "required": ["doc_id", "art"],
            },
            "output_schema": {
                "type": "object",
                "properties": {
                    "ok": {"type": "boolean"},
                    "doc": {"type": "string"},
                    "art": {"type": "string"},
                    "dof": {"type": "string"},
                    "citable": {"type": "boolean"},
                    "url": {"type": "string"},
                    "txt": {"type": "string"},
                },
            },
            "exit_codes": _EXIT_CODES_DOC,
        },
        "dof consultar": {
            "cmd": "dof consultar",
            "local_only": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "fecha": {"type": "string"},
                    "tipo": {"type": "string"},
                    "entidad": {"type": "string"},
                    "pub_id": {"type": "string"},
                    "completo": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 5},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": _EXIT_CODES_DOC,
        },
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
