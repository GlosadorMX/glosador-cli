"""Subcomandos CLI para las 12 herramientas remotas de Glosador MCP.

Regla de aislamiento: este modulo NO debe importar `httpx` ni
`glosador_cli.mcp_client` en el nivel superior; solo se cargan bajo demanda
cuando se invoca un comando remoto.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import typer

from glosador_cli.contract import ExitCode, emit, emit_error

_BIBLIOTECA_ACTIONS = frozenset(
    {
        "crear_carpeta",
        "renombrar_carpeta",
        "agregar_documentos",
        "quitar_documentos",
        "ligar_nota",
        "desligar_nota",
        "crear_nota",
        "editar_nota",
        "importar_nota",
    }
)
_BIBLIOTECA_RECURSOS = frozenset({"carpetas", "carpeta", "notas", "nota", "vigencia"})
_BIBLIOTECA_VISTAS = frozenset({"md", "bloques", "ndjson"})
_RADAR_ACTIONS = frozenset({"crear", "editar", "pausar", "activar", "marcar_vista"})
_FEEDBACK_TYPES = frozenset(
    {
        "missing_result",
        "wrong_result",
        "false_positive",
        "bad_citation",
        "broken_link",
        "stale_law",
        "other",
    }
)
_FEEDBACK_TYPE_ALIASES = {
    "stale_content": "stale_law",
    "sugerencia": "other",
    "suggestion": "other",
}


def _call_glosador_mcp(
    tool: str,
    args: dict[str, Any],
    normalizer: Callable[[dict[str, Any]], dict[str, Any]],
    fmt: str | None,
    *,
    endpoint: str | None = None,
    api_key_env: str = "GLOSADOR_API_KEY",
    profile_name: str | None = None,
    read_only: bool = True,
    timeout: float | None = None,
    raw_output: bool = False,
    structured_output: bool = False,
) -> dict[str, Any]:
    # Importacion diferida para que `compliance`, `profile` y `doctor` nunca carguen `httpx`.
    from glosador_cli.mcp_client import (
        AuthError,
        DEFAULT_MCP_TIMEOUT,
        GlosadorMcpClient,
        SourceUnverifiableError,
        prune_server_bloat,
    )

    try:
        with GlosadorMcpClient(
            endpoint=endpoint,
            api_key_env=api_key_env,
            profile_name=profile_name,
            timeout=timeout if timeout is not None else DEFAULT_MCP_TIMEOUT,
        ) as client:
            raw_payload = client.call_tool(tool, args, read_only=read_only)
        if raw_output:
            return {"ok": True, **raw_payload}
        if structured_output:
            return {"ok": True, **prune_server_bloat(raw_payload)}
        return normalizer(raw_payload)
    except AuthError as exc:
        emit_error("AUTH_ERROR", str(exc), ExitCode.AUTH_ERROR, fmt=fmt)
    except SourceUnverifiableError as exc:
        emit_error("SOURCE_UNVERIFIABLE", str(exc), ExitCode.SOURCE_UNVERIFIABLE, fmt=fmt)


def _read_json_any(path_arg: str, *, fmt: str | None) -> Any:
    try:
        raw_text = sys.stdin.read() if path_arg == "-" else Path(path_arg).read_text(encoding="utf-8")
        return json.loads(raw_text)
    except FileNotFoundError:
        emit_error("INVALID_INPUT", f"Archivo no encontrado: {path_arg}", ExitCode.INVALID_INPUT, fmt=fmt)
    except json.JSONDecodeError as exc:
        emit_error("INVALID_INPUT", f"JSON invalido: {exc.msg}", ExitCode.INVALID_INPUT, fmt=fmt)
    except OSError as exc:
        emit_error("INVALID_INPUT", f"No se pudo leer entrada: {exc}", ExitCode.INVALID_INPUT, fmt=fmt)


def _parse_ley_ref(spec: str, *, fmt: str | None) -> dict[str, Any]:
    parts = [p.strip() for p in spec.split(":")]
    if len(parts) < 2 or len(parts) > 4 or not parts[0] or not parts[1]:
        emit_error(
            "INVALID_INPUT",
            f"Referencia batch invalida '{spec}'. Usa <doc_id>:<art>[:<fraccion>[:<inciso>]].",
            ExitCode.INVALID_INPUT,
            fmt=fmt,
        )
    item: dict[str, Any] = {"documento": parts[0], "articulo": parts[1]}
    if len(parts) >= 3 and parts[2]:
        item["fraccion"] = parts[2]
    if len(parts) >= 4 and parts[3]:
        item["inciso"] = parts[3]
    return item


def _extract_consultas_list(raw: Any, *, fmt: str | None) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("consultas"), list):
        items = raw["consultas"]
    else:
        emit_error(
            "INVALID_INPUT",
            "El archivo debe ser una lista JSON o un objeto con 'consultas[]'.",
            ExitCode.INVALID_INPUT,
            fmt=fmt,
        )
    if not items or len(items) > 30 or not all(isinstance(x, dict) for x in items):
        emit_error(
            "INVALID_INPUT",
            "Se requieren entre 1 y 30 objetos de consulta en el lote.",
            ExitCode.INVALID_INPUT,
            fmt=fmt,
        )
    return items


def register_mcp_commands(
    app: typer.Typer,
    *,
    typer_kw: dict[str, Any],
    epilog_fn: Callable[[list[str]], str],
    group_help_fn: Callable[[typer.Context], None],
    opts_fn: Callable[[typer.Context], Any],
    pick_fn: Callable[..., Any],
    resolve_profile_fn: Callable[..., tuple[Any, Any]],
    resolve_fmt_fn: Callable[[str | None, Any, Any], str | None],
) -> None:
    """Registra los 7 grupos MCP (13 subcomandos) en la app Typer principal."""

    ley_app = typer.Typer(
        help="Consulta y lectura de leyes vigentes en Glosador (requiere API key).",
        epilog=epilog_fn([
            'glosador ley buscar "LFPIORPI" --limit 5',
            "glosador ley estructura lfpiorpi",
            "glosador ley leer lfpiorpi --art 32 --fraccion I",
            "glosador ley leer-batch lfpiorpi:32 cff:69-B",
        ]),
        **typer_kw,
    )
    dof_app = typer.Typer(
        help="Consulta individual o por lote del Diario Oficial de la Federacion.",
        epilog=epilog_fn([
            'glosador dof consultar "UMA 2026" --limit 2',
            "glosador dof consultar --fecha 2026-08-07 --entidad SHCP",
            "glosador dof consultar --pub-id gJ2kbEkqt5vBvmBiebg --completo",
        ]),
        **typer_kw,
    )
    juris_app = typer.Typer(
        help="Busqueda y lectura de tesis y jurisprudencia del SJF en Glosador.",
        epilog=epilog_fn([
            'glosador juris consultar "beneficiario controlador" --limit 5',
            "glosador juris consultar --registro 2032415",
            "glosador juris consultar --doc cff --art 69-B",
        ]),
        **typer_kw,
    )
    biblioteca_app = typer.Typer(
        help="Consulta y gestion de carpetas y notas privadas en tu Biblioteca Glosador.",
        epilog=epilog_fn([
            "glosador biblioteca consultar --recurso carpetas",
            "glosador biblioteca consultar --recurso notas --q PLD",
            'glosador biblioteca gestionar crear_carpeta --carpeta "Inmobiliario" --dry-run',
        ]),
        **typer_kw,
    )
    radar_app = typer.Typer(
        help="Consulta y gestion de alertas personales en Radar Legal (DOF/gacetas).",
        epilog=epilog_fn([
            "glosador radar consultar --solo-no-vistas",
            'glosador radar gestionar crear --nombre "UMA" --palabra-clave "UMA"',
        ]),
        **typer_kw,
    )
    cuenta_app = typer.Typer(
        help="Consulta publica de planes, cuotas y enlaces de contratacion en Glosador.",
        epilog=epilog_fn(["glosador cuenta planes"]),
        **typer_kw,
    )
    feedback_app = typer.Typer(
        help="Envia reportes de errores o sugerencias de mejora a Glosador (sin PII).",
        epilog=epilog_fn([
            'glosador feedback enviar missing_result --tool ley_buscar --query "NMX-R-025"',
            'glosador feedback enviar sugerencia --comment "Agregar filtro por vigencia"',
        ]),
        **typer_kw,
    )
    kyc_app = typer.Typer(
        help="Revision KYC determinista en Glosador MCP (CFF 69/69-B/69-B Bis y sanciones internacionales).",
        epilog=epilog_fn([
            'glosador kyc revisar "Constructora Demo SA de CV" --rfc CDE190101AA1',
            "glosador kyc revisar --input lote_contrapartes.json",
        ]),
        **typer_kw,
    )
    listas_app = typer.Typer(
        help="Alias de revision KYC y listas restrictivas (ver `glosador kyc revisar`).",
        epilog=epilog_fn([
            'glosador listas verificar "Constructora Demo SA de CV" --rfc CDE190101AA1',
            "glosador listas verificar --input lote_contrapartes.json",
        ]),
        **typer_kw,
    )

    for grp in (ley_app, dof_app, juris_app, biblioteca_app, radar_app, cuenta_app, feedback_app, kyc_app, listas_app):
        grp.callback(invoke_without_command=True)(group_help_fn)

    app.add_typer(ley_app, name="ley", short_help="Consulta y lectura de leyes en Glosador.")
    app.add_typer(dof_app, name="dof", short_help="Consulta del Diario Oficial (DOF).")
    app.add_typer(juris_app, name="juris", short_help="Jurisprudencia y tesis del SJF.")
    app.add_typer(biblioteca_app, name="biblioteca", short_help="Carpetas y notas privadas en Glosador.")
    app.add_typer(radar_app, name="radar", short_help="Alertas personales de Radar Legal.")
    app.add_typer(cuenta_app, name="cuenta", short_help="Consulta de planes y limites.")
    app.add_typer(feedback_app, name="feedback", short_help="Envia reportes de calidad a Glosador.")
    app.add_typer(kyc_app, name="kyc", short_help="Revision KYC y listas restrictivas en Glosador.")
    app.add_typer(listas_app, name="listas", short_help="Alias de revision KYC en Glosador.")

    def _ctx(ctx: typer.Context, fmt_arg: str | None, raw_arg: bool) -> tuple[Any, Any, str | None, bool, bool]:
        o = opts_fn(ctx)
        pre_fmt = pick_fn(fmt_arg, o.fmt)
        prof, _ = resolve_profile_fn(o, fmt=pre_fmt)
        resolved_fmt = resolve_fmt_fn(fmt_arg, o, prof)
        use_raw = bool(raw_arg or getattr(o, "raw", False))
        use_structured = bool(getattr(o, "structured", False))
        return o, prof, resolved_fmt, use_raw, use_structured

    def _invoke(
        tool: str,
        args: dict[str, Any],
        normalizer: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        prof: Any,
        fmt: str | None,
        raw_output: bool,
        structured_output: bool,
        read_only: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return _call_glosador_mcp(
            tool,
            args,
            normalizer,
            fmt,
            endpoint=prof.mcp_url if prof else None,
            api_key_env=prof.api_key_env if prof else "GLOSADOR_API_KEY",
            profile_name=prof.name if prof else None,
            read_only=read_only,
            timeout=timeout,
            raw_output=raw_output,
            structured_output=structured_output,
        )

    # ── ley ──────────────────────────────────────────────────────────────

    @ley_app.command(
        "buscar",
        short_help="Busca leyes, reglamentos y NOM.",
        epilog=epilog_fn([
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
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Busca instrumentos legislativos en el corpus vivo de Glosador."""
        from glosador_cli.mcp_client import normalize_ley_buscar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        resolved_limit = pick_fn(limit, o.limit, 5)
        payload = _invoke(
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
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=resolved_limit,
            out=pick_fn(out, o.out),
        )

    @ley_app.command(
        "estructura",
        short_help="Indice de secciones sin texto completo.",
        epilog=epilog_fn([
            "glosador ley estructura lfpiorpi",
            "glosador ley estructura cff --limit 10 --format json",
        ]),
    )
    def cmd_ley_estructura(
        ctx: typer.Context,
        doc_id: str = typer.Argument(..., help="Sigla o identificador del instrumento (ej. lfpiorpi, cff)."),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de secciones en items[]."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Obtiene el indice estructural de una ley (titulos/capitulos) podando texto largo."""
        from glosador_cli.mcp_client import normalize_ley_estructura

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        payload = _invoke(
            "ley_leer",
            {"documento": doc_id},
            normalize_ley_estructura,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=pick_fn(limit, o.limit),
            out=pick_fn(out, o.out),
        )

    @ley_app.command(
        "leer",
        short_help="Lee un articulo citable exacto.",
        epilog=epilog_fn([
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
        extracto: str = typer.Option("", "--extracto", help="Frase a localizar dentro del articulo."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Lee un articulo citable exacto en Glosador (consulta abierta fuera de corpus/)."""
        from glosador_cli.mcp_client import normalize_ley_leer

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        payload = _invoke(
            "ley_leer",
            {
                "documento": doc_id,
                "articulo": art,
                "fraccion": fraccion,
                "inciso": inciso,
                "apartado": apartado,
                "extracto": extracto,
            },
            normalize_ley_leer,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            out=pick_fn(out, o.out),
        )

    @ley_app.command(
        "leer-batch",
        short_help="Lee hasta 30 articulos en un lote.",
        epilog=epilog_fn([
            "glosador ley leer-batch lfpiorpi:32 lfpiorpi:18:VII cff:69-B",
            "glosador ley leer-batch --input consultas.json",
        ]),
    )
    def cmd_ley_leer_batch(
        ctx: typer.Context,
        refs: list[str] = typer.Argument(None, help="Referencias <doc>:<art>[:<fraccion>[:<inciso>]]."),
        input: str | None = typer.Option(None, "--input", help="JSON lista o {consultas:[...]} o '-'."),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados en items[]."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Lee hasta 30 articulos en una sola llamada con fallos parciales aislados."""
        from glosador_cli.mcp_client import BATCH_MCP_TIMEOUT, normalize_ley_leer_batch

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        consultas: list[dict[str, Any]] = []
        if refs:
            consultas.extend(_parse_ley_ref(r, fmt=resolved_fmt) for r in refs)
        if input is not None:
            consultas.extend(_extract_consultas_list(_read_json_any(input, fmt=resolved_fmt), fmt=resolved_fmt))
        if not consultas or len(consultas) > 30:
            emit_error(
                "INVALID_INPUT",
                "Proporciona entre 1 y 30 referencias (<doc>:<art>) o --input <json|->.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )

        payload = _invoke(
            "ley_leer_batch",
            {"consultas": consultas},
            normalize_ley_leer_batch,
            prof=prof,
            fmt=resolved_fmt,
            timeout=BATCH_MCP_TIMEOUT,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=pick_fn(limit, o.limit),
            out=pick_fn(out, o.out),
        )

    # ── dof ──────────────────────────────────────────────────────────────

    @dof_app.command(
        "consultar",
        short_help="Busca o lee publicaciones del DOF.",
        epilog=epilog_fn([
            'glosador dof consultar "UMA 2026" --limit 2',
            "glosador dof consultar --fecha 2026-08-07 --entidad SHCP",
            "glosador dof consultar --pub-id gJ2kbEkqt5vBvmBiebg --completo",
        ]),
    )
    def cmd_dof_consultar(
        ctx: typer.Context,
        query: str = typer.Argument("", help="Texto o instrumento a buscar."),
        fecha: str = typer.Option("", "--fecha", help="Fecha: YYYY, YYYY-MM, YYYY-MM-DD o A..B."),
        anio: str = typer.Option("", "--anio", help="Ano de publicacion (YYYY)."),
        dias: int = typer.Option(0, "--dias", help="Ultimos N dias hacia atras (1 a 366)."),
        tipo: str = typer.Option("", "--tipo", help="Tipo de publicacion (Decreto, Acuerdo, NOM)."),
        entidad: str = typer.Option("", "--entidad", help="Dependencia o entidad emisora (ej. SHCP)."),
        instrumento: str = typer.Option("", "--instrumento", help="Instrumento (ej. RMF, LISR)."),
        unidad: str = typer.Option("", "--unidad", help="Unidad dentro del instrumento (ej. 2.8.1.5)."),
        pub_id: str = typer.Option("", "--pub-id", help="ID de publicacion DOF exacta."),
        extracto: str = typer.Option("", "--extracto", help="Frase a localizar en la publicacion."),
        completo: bool = typer.Option(False, "--completo", help="Solicita contenido integro."),
        offset: int = typer.Option(0, "--offset", help="Desplazamiento base 0 para paginacion."),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados (default 5, max 50)."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Consulta publicaciones en el Diario Oficial de la Federacion."""
        from glosador_cli.mcp_client import normalize_dof_consultar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        resolved_limit = pick_fn(limit, o.limit, 5)
        if not (query.strip() or fecha.strip() or pub_id.strip() or instrumento.strip() or anio.strip() or dias > 0):
            emit_error(
                "INVALID_INPUT",
                "Proporciona query, --fecha, --pub-id, --instrumento, --anio o --dias.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        args: dict[str, Any] = {
            "query": query,
            "fecha": fecha,
            "anio": anio,
            "dias": dias if dias > 0 else None,
            "tipo": tipo,
            "entidad": entidad,
            "instrumento": instrumento,
            "unidad": unidad,
            "publicacion_id": pub_id,
            "extracto": extracto,
            "offset": offset if offset > 0 else None,
            "max_resultados": min(max(int(resolved_limit), 1), 50),
        }
        if completo:
            args["contenido"] = "completo"

        payload = _invoke(
            "dof_consultar",
            args,
            normalize_dof_consultar,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=resolved_limit,
            out=pick_fn(out, o.out),
        )

    @dof_app.command(
        "consultar-batch",
        short_help="Ejecuta hasta 20 consultas DOF en lote via dof_consultar.",
        epilog=epilog_fn([
            "glosador dof consultar-batch --input lote_dof.json",
        ]),
    )
    def cmd_dof_consultar_batch(
        ctx: typer.Context,
        input: str = typer.Option(..., "--input", help="JSON lista o {consultas:[...]} o '-' (1 a 20)."),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados en items[]."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Ejecuta hasta 20 busquedas/lecturas del DOF en una sola llamada via dof_consultar(consultas=...)."""
        from glosador_cli.mcp_client import BATCH_MCP_TIMEOUT, normalize_dof_consultar_batch

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        consultas = _extract_consultas_list(_read_json_any(input, fmt=resolved_fmt), fmt=resolved_fmt)
        if len(consultas) > 20:
            emit_error(
                "INVALID_INPUT",
                "dof consultar-batch admite maximo 20 consultas por llamada.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        payload = _invoke(
            "dof_consultar",
            {"consultas": consultas},
            normalize_dof_consultar_batch,
            prof=prof,
            fmt=resolved_fmt,
            timeout=BATCH_MCP_TIMEOUT,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=pick_fn(limit, o.limit),
            out=pick_fn(out, o.out),
        )

    # ── juris ────────────────────────────────────────────────────────────

    @juris_app.command(
        "consultar",
        short_help="Busca o lee tesis del SJF.",
        epilog=epilog_fn([
            'glosador juris consultar "beneficiario controlador" --limit 3',
            "glosador juris consultar --registro 2032415",
            "glosador juris consultar --doc cff --art 69-B --tipo jurisprudencia",
        ]),
    )
    def cmd_juris_consultar(
        ctx: typer.Context,
        query: str = typer.Argument("", help="Termino a buscar en tesis SJF (min 2 chars)."),
        registro: str = typer.Option("", "--registro", help="Registro digital exacto (omite filtros)."),
        doc: str = typer.Option("", "--doc", help="Ley/instrumento para cruzar con jurisprudencia."),
        art: str = typer.Option("", "--art", help="Articulo de --doc (requiere --doc)."),
        materia: str = typer.Option("", "--materia", help="Materia (ej. Penal, Laboral, Administrativa)."),
        tipo: str = typer.Option("", "--tipo", help="jurisprudencia o aislada."),
        epoca: str = typer.Option("", "--epoca", help="Epoca numerica (ej. 11)."),
        dias: int = typer.Option(0, "--dias", help="Tesis publicadas en los ultimos N dias."),
        incluir_historicas: bool = typer.Option(
            False, "--incluir-historicas", help="Incluye epocas anteriores a las vigentes."
        ),
        modo_rapido: bool = typer.Option(
            False, "--modo-rapido", help="Omite busquedas amplias de respaldo."
        ),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de resultados (default 5, max 15)."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo (incluye vectores)."),
    ) -> None:
        """Busca tesis/jurisprudencia en el SJF o lee un registro digital podando vectores."""
        from glosador_cli.mcp_client import normalize_jurisprudencia_consultar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        resolved_limit = pick_fn(limit, o.limit, 5)
        if art.strip() and not doc.strip():
            emit_error(
                "INVALID_INPUT",
                "La opcion --art requiere especificar --doc.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        clean_tipo = tipo.strip().lower()
        if clean_tipo and clean_tipo not in {"jurisprudencia", "aislada"}:
            emit_error(
                "INVALID_INPUT",
                "--tipo debe ser 'jurisprudencia' o 'aislada'.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        if not (query.strip() or registro.strip() or doc.strip() or dias > 0):
            emit_error(
                "INVALID_INPUT",
                "Proporciona query, --registro, --doc o --dias.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )

        args: dict[str, Any] = {
            "query": query,
            "registro": registro,
            "documento": doc,
            "articulo": art,
            "materia": materia,
            "tipo": clean_tipo,
            "epoca": epoca,
            "dias": dias if dias > 0 else None,
            "incluir_historicas": True if incluir_historicas else None,
            "modo_rapido": True if modo_rapido else None,
            "max_resultados": min(max(int(resolved_limit), 1), 15),
        }
        payload = _invoke(
            "jurisprudencia_consultar",
            args,
            normalize_jurisprudencia_consultar,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=resolved_limit,
            out=pick_fn(out, o.out),
        )

    # ── biblioteca ───────────────────────────────────────────────────────

    @biblioteca_app.command(
        "consultar",
        short_help="Lista carpetas, notas o vigencia.",
        epilog=epilog_fn([
            "glosador biblioteca consultar",
            'glosador biblioteca consultar --recurso carpeta --carpeta "Fiscal"',
            "glosador biblioteca consultar --recurso notas --q apartado",
        ]),
    )
    def cmd_biblioteca_consultar(
        ctx: typer.Context,
        recurso: str = typer.Option(
            "", "--recurso", help="carpetas, carpeta, notas, nota o vigencia."
        ),
        carpeta: str = typer.Option("", "--carpeta", help="Nombre o ID de carpeta propia."),
        nota: str = typer.Option("", "--nota", help="ID, slug o titulo de nota propia."),
        q: str = typer.Option("", "--q", help="Filtro al listar notas."),
        vista: str = typer.Option("md", "--vista", help="Vista de nota: md, bloques o ndjson."),
        incluir_vigencia: bool = typer.Option(
            False, "--incluir-vigencia", help="Resumen de vigencia al consultar carpeta."
        ),
        offset: int = typer.Option(0, "--offset", help="Posicion inicial desde 0."),
        limit: int | None = typer.Option(None, "--limit", help="Tamano de pagina (1 a 50, default 25)."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Consulta carpetas, notas o vigencia de fundamentos en tu Biblioteca privada."""
        from glosador_cli.mcp_client import normalize_biblioteca_consultar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        if recurso.strip() and recurso.strip() not in _BIBLIOTECA_RECURSOS:
            emit_error(
                "INVALID_INPUT",
                f"recurso invalido: {recurso}. Usa: {', '.join(sorted(_BIBLIOTECA_RECURSOS))}",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        if vista.strip() and vista.strip() not in _BIBLIOTECA_VISTAS:
            emit_error(
                "INVALID_INPUT",
                f"vista invalida: {vista}. Usa md, bloques o ndjson.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        resolved_limit = pick_fn(limit, o.limit, 25)
        args: dict[str, Any] = {
            "recurso": recurso.strip(),
            "carpeta": carpeta,
            "nota": nota,
            "q": q,
            "vista": vista.strip(),
            "incluir_vigencia": True if incluir_vigencia else None,
            "offset": max(int(offset), 0) if offset > 0 else None,
            "limit": min(max(int(resolved_limit), 1), 50),
        }
        payload = _invoke(
            "biblioteca_consultar",
            args,
            normalize_biblioteca_consultar,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=resolved_limit,
            out=pick_fn(out, o.out),
        )

    @biblioteca_app.command(
        "gestionar",
        short_help="Edita carpetas/notas (requiere mcp.write).",
        epilog=epilog_fn([
            'glosador biblioteca gestionar crear_carpeta --carpeta "Amparo" --dry-run',
            'glosador biblioteca gestionar agregar_documentos --carpeta "Amparo" --doc-ids lfpiorpi,cff',
        ]),
    )
    def cmd_biblioteca_gestionar(
        ctx: typer.Context,
        accion: str = typer.Argument(
            ...,
            help="crear_carpeta, renombrar_carpeta, agregar_documentos, quitar_documentos, ligar_nota, desligar_nota, crear_nota, editar_nota o importar_nota.",
        ),
        carpeta: str = typer.Option("", "--carpeta", help="Nombre o ID de carpeta."),
        carpeta_padre: str = typer.Option("", "--carpeta-padre", help="Carpeta padre opcional."),
        nombre_nuevo: str = typer.Option("", "--nombre-nuevo", help="Nuevo nombre en renombrar_carpeta."),
        tipo: str = typer.Option("ley", "--tipo", help="Tipo de carpeta (ley, dof, licitacion, edicto, tesis, tema, nota)."),
        descripcion: str = typer.Option("", "--descripcion", help="Descripcion de la carpeta."),
        icono: str = typer.Option("", "--icono", help="Icono de la carpeta."),
        doc_ids: str = typer.Option("", "--doc-ids", help="IDs separados por coma (max 50)."),
        nota: str = typer.Option("", "--nota", help="ID, slug o titulo de nota propia."),
        titulo: str = typer.Option("", "--titulo", help="Titulo de la nota."),
        contenido_md: str = typer.Option("", "--contenido-md", help="Cuerpo Markdown de la nota."),
        contenido_file: Path | None = typer.Option(None, "--contenido-file", help="Lee cuerpo Markdown desde archivo UTF-8."),
        base_version: int = typer.Option(0, "--base-version", help="Version leida requerida en editar_nota (>0)."),
        ops_json: str = typer.Option("", "--ops-json", help="Operaciones JSON por bloque en editar_nota."),
        resolver_citas: bool = typer.Option(True, "--resolver-citas/--no-resolver-citas", help="Convierte citas en fundamentos."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Previsualiza cambios sin guardar en servidor."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Modifica carpetas o notas privadas (requiere scope mcp.write; 0 reintentos)."""
        from glosador_cli.mcp_client import normalize_biblioteca_gestionar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        clean_accion = accion.strip()
        if clean_accion not in _BIBLIOTECA_ACTIONS:
            emit_error(
                "INVALID_INPUT",
                f"Accion invalida: {clean_accion}. Permitidas: {', '.join(sorted(_BIBLIOTECA_ACTIONS))}",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        body_md = contenido_md
        if contenido_file is not None:
            try:
                body_md = contenido_file.read_text(encoding="utf-8")
            except OSError as exc:
                emit_error(
                    "INVALID_INPUT",
                    f"No se pudo leer --contenido-file: {exc}",
                    ExitCode.INVALID_INPUT,
                    fmt=resolved_fmt,
                )
        docs_list = [d.strip() for d in doc_ids.split(",") if d.strip()] if doc_ids.strip() else None
        args: dict[str, Any] = {
            "accion": clean_accion,
            "carpeta": carpeta,
            "carpeta_padre": carpeta_padre,
            "nombre_nuevo": nombre_nuevo,
            "tipo": tipo,
            "descripcion": descripcion,
            "icono": icono,
            "doc_ids": docs_list,
            "nota": nota,
            "titulo": titulo,
            "contenido_md": body_md,
            "base_version": base_version if base_version > 0 else None,
            "ops_json": ops_json,
            "resolver_citas": resolver_citas,
            "dry_run": dry_run,
        }
        payload = _invoke(
            "biblioteca_gestionar",
            args,
            normalize_biblioteca_gestionar,
            prof=prof,
            fmt=resolved_fmt,
            read_only=False,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            out=pick_fn(out, o.out),
        )

    # ── radar ────────────────────────────────────────────────────────────

    @radar_app.command(
        "consultar",
        short_help="Lista reglas y coincidencias de Radar.",
        epilog=epilog_fn([
            "glosador radar consultar",
            "glosador radar consultar --solo-no-vistas --limit 10",
        ]),
    )
    def cmd_radar_consultar(
        ctx: typer.Context,
        solo_no_vistas: bool = typer.Option(
            False, "--solo-no-vistas", help="Limita coincidencias recientes a las no vistas."
        ),
        limit: int | None = typer.Option(None, "--limit", help="Maximo de coincidencias (1 a 50, default 25)."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Consulta reglas activas/pausadas y coincidencias recientes en Radar Legal."""
        from glosador_cli.mcp_client import normalize_radar_consultar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        resolved_limit = pick_fn(limit, o.limit, 25)
        payload = _invoke(
            "radar_consultar",
            {
                "incluir_vistas": not solo_no_vistas,
                "limite": min(max(int(resolved_limit), 1), 50),
            },
            normalize_radar_consultar,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=resolved_limit,
            out=pick_fn(out, o.out),
        )

    @radar_app.command(
        "gestionar",
        short_help="Crea o edita alertas (requiere mcp.write).",
        epilog=epilog_fn([
            'glosador radar gestionar crear --nombre "SHCP UMA" --autoridad SHCP --palabra-clave "UMA"',
            "glosador radar gestionar pausar --regla-id 4",
        ]),
    )
    def cmd_radar_gestionar(
        ctx: typer.Context,
        accion: str = typer.Argument(
            ..., help="crear, editar, pausar, activar o marcar_vista (editar reemplaza filtros omitidos)."
        ),
        regla_id: int = typer.Option(0, "--regla-id", help="ID de regla (requerido en editar, pausar, activar)."),
        match_id: int = typer.Option(0, "--match-id", help="ID de coincidencia (requerido en marcar_vista)."),
        nombre: str = typer.Option("", "--nombre", help="Nombre visible de la regla."),
        palabra_clave: str = typer.Option("", "--palabra-clave", help="Texto de alerta."),
        autoridad: str = typer.Option("", "--autoridad", help="Autoridad emisora."),
        tipo: str = typer.Option("", "--tipo", help="Tipo de publicacion."),
        seccion: str = typer.Option("", "--seccion", help="Seccion del DOF."),
        firmante: str = typer.Option("", "--firmante", help="Firmante de la publicacion."),
        prioridad: str = typer.Option("normal", "--prioridad", help="Prioridad de la regla."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Administra reglas personales de Radar Legal (requiere mcp.write; 0 reintentos)."""
        from glosador_cli.mcp_client import normalize_radar_gestionar

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        clean_accion = accion.strip()
        if clean_accion not in _RADAR_ACTIONS:
            emit_error(
                "INVALID_INPUT",
                f"Accion invalida: {clean_accion}. Permitidas: {', '.join(sorted(_RADAR_ACTIONS))}",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        if clean_accion in {"editar", "pausar", "activar"} and regla_id <= 0:
            emit_error(
                "INVALID_INPUT",
                f"La accion '{clean_accion}' requiere --regla-id positivo.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        if clean_accion == "marcar_vista" and match_id <= 0:
            emit_error(
                "INVALID_INPUT",
                "La accion 'marcar_vista' requiere --match-id positivo.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )

        args: dict[str, Any] = {
            "accion": clean_accion,
            "regla_id": regla_id if regla_id > 0 else None,
            "match_id": match_id if match_id > 0 else None,
            "nombre": nombre,
            "palabra_clave": palabra_clave,
            "autoridad": autoridad,
            "tipo": tipo,
            "seccion": seccion,
            "firmante": firmante,
            "prioridad": prioridad,
        }
        payload = _invoke(
            "radar_gestionar",
            args,
            normalize_radar_gestionar,
            prof=prof,
            fmt=resolved_fmt,
            read_only=False,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            out=pick_fn(out, o.out),
        )

    # ── cuenta ───────────────────────────────────────────────────────────

    @cuenta_app.command(
        "planes",
        short_help="Lista planes y cuotas disponibles.",
        epilog=epilog_fn([
            "glosador cuenta planes",
            "glosador cuenta planes --format json",
        ]),
    )
    def cmd_cuenta_planes(
        ctx: typer.Context,
        limit: int | None = typer.Option(None, "--limit", help="Maximo de planes en items[]."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda resultado completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Consulta catalogo actual de planes y cuotas en Glosador."""
        from glosador_cli.mcp_client import normalize_cuenta_planes

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        payload = _invoke(
            "cuenta_ver_planes",
            {},
            normalize_cuenta_planes,
            prof=prof,
            fmt=resolved_fmt,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            limit=pick_fn(limit, o.limit),
            out=pick_fn(out, o.out),
        )

    # ── feedback ─────────────────────────────────────────────────────────

    @feedback_app.command(
        "enviar",
        short_help="Reporta errores, normas desactualizadas o sugerencias.",
        epilog=epilog_fn([
            'glosador feedback enviar missing_result --tool ley_buscar --query "NMX-R-025"',
            'glosador feedback enviar sugerencia --comment "Agregar filtro por vigencia"',
        ]),
    )
    def cmd_feedback_enviar(
        ctx: typer.Context,
        feedback_type: str = typer.Argument(
            ...,
            help="missing_result, wrong_result, false_positive, bad_citation, broken_link, stale_law, other o sugerencia.",
        ),
        tool: str = typer.Option("", "--tool", help="Herramienta MCP relacionada."),
        comment: str = typer.Option("", "--comment", help="Descripcion breve del error o sugerencia (sin correos/secretos/PII)."),
        expected: str = typer.Option("", "--expected", help="Resultado esperado."),
        query: str = typer.Option("", "--query", help="Consulta original (solo hash/longitud en servidor)."),
        result_id: str = typer.Option("", "--result-id", help="ID del resultado relacionado."),
        request_id: str = typer.Option("", "--request-id", help="ID de solicitud relacionado."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min o json."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda recibo completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Envia reportes de error o sugerencias tecnicas al servidor Glosador (0 reintentos)."""
        from glosador_cli.mcp_client import normalize_feedback

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        raw_type = feedback_type.strip().casefold()
        clean_type = _FEEDBACK_TYPE_ALIASES.get(raw_type, raw_type)
        if clean_type not in _FEEDBACK_TYPES:
            emit_error(
                "INVALID_INPUT",
                f"feedback_type invalido: {raw_type}. Permitidos: {', '.join(sorted(_FEEDBACK_TYPES))} (o alias sugerencia)",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )
        payload = _invoke(
            "feedback",
            {
                "feedback_type": clean_type,
                "tool_name": tool,
                "comment": comment,
                "expected": expected,
                "query": query,
                "result_id": result_id,
                "related_request_id": request_id,
            },
            normalize_feedback,
            prof=prof,
            fmt=resolved_fmt,
            read_only=False,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            out=pick_fn(out, o.out),
        )

    # ── kyc (tool MCP nativa: revision_kyc) ──────────────────────────────

    @kyc_app.command(
        "revisar",
        short_help="Cruza persona, RFC o lote contra listas SAT CFF y sanciones internacionales.",
        epilog=epilog_fn([
            'glosador kyc revisar "Constructora Demo SA de CV" --rfc CDE190101AA1',
            'glosador kyc revisar "Holding Offshore" --jurisdiccion VG,PA --umbral 0.80',
            "glosador kyc revisar --input lote_contrapartes.json",
        ]),
    )
    def cmd_kyc_revisar(
        ctx: typer.Context,
        nombre: str = typer.Argument("", help="Nombre o razon social a revisar (opcional si usas --rfc o --input)."),
        rfc: str = typer.Option("", "--rfc", help="RFC de la persona fisica o moral."),
        alias: list[str] = typer.Option([], "--alias", help="Alias o denominacion alterna (repetible)."),
        jurisdiccion: str = typer.Option("", "--jurisdiccion", help="Codigos ISO-2 separados por coma (ej. VG,PA)."),
        input: str = typer.Option("", "--input", help="JSON con lista de objetivos o {objetivos:[...]} o '-'."),
        umbral: float = typer.Option(0.78, "--umbral", help="Umbral fuzzy de nombres (0.50 a 1.00)."),
        fecha: str = typer.Option("", "--fecha", help="Fecha de referencia YYYY-MM-DD opcional."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda dictamen completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Cruza identidad o lote contra el corte KYC de Glosador MCP (0 retencion de PII)."""
        from glosador_cli.mcp_client import BATCH_MCP_TIMEOUT, normalize_revision_kyc

        o, prof, resolved_fmt, use_raw, use_structured = _ctx(ctx, format, raw)
        if not (0.5 <= umbral <= 1.0):
            emit_error(
                "INVALID_INPUT",
                "--umbral debe estar entre 0.50 y 1.00.",
                ExitCode.INVALID_INPUT,
                fmt=resolved_fmt,
            )

        args: dict[str, Any] = {"umbral": umbral, "fecha": fecha.strip() or None}
        is_batch = bool(input.strip())
        if is_batch:
            raw_obj = _read_json_any(input.strip(), fmt=resolved_fmt)
            objetivos = (
                raw_obj
                if isinstance(raw_obj, list)
                else (raw_obj.get("objetivos") if isinstance(raw_obj, dict) else None)
            )
            if not isinstance(objetivos, list) or not objetivos or not all(isinstance(x, dict) for x in objetivos):
                emit_error(
                    "INVALID_INPUT",
                    "--input debe contener una lista JSON no vacia de objetos o {'objetivos': [...]}.",
                    ExitCode.INVALID_INPUT,
                    fmt=resolved_fmt,
                )
            args["objetivos"] = objetivos
        else:
            if not nombre.strip() and not rfc.strip():
                emit_error(
                    "INVALID_INPUT",
                    "Proporciona NOMBRE, --rfc o --input con un lote JSON.",
                    ExitCode.INVALID_INPUT,
                    fmt=resolved_fmt,
                )
            jurs = [j.strip().upper() for j in jurisdiccion.split(",") if j.strip()] if jurisdiccion.strip() else None
            clean_aliases = [a.strip() for a in alias if a.strip()] or None
            args.update(
                {
                    "nombre": nombre.strip(),
                    "rfc": rfc.strip(),
                    "aliases": clean_aliases,
                    "jurisdicciones": jurs,
                }
            )

        payload = _invoke(
            "revision_kyc",
            args,
            normalize_revision_kyc,
            prof=prof,
            fmt=resolved_fmt,
            timeout=BATCH_MCP_TIMEOUT if is_batch else None,
            raw_output=use_raw,
            structured_output=use_structured,
        )
        emit(
            payload,
            exit_code=ExitCode.OK,
            fmt=resolved_fmt,
            fields=pick_fn(fields, o.fields),
            out=pick_fn(out, o.out),
        )

    @listas_app.command(
        "verificar",
        short_help="Alias de `glosador kyc revisar` (revision KYC contra listas y CFF).",
        epilog=epilog_fn([
            'glosador listas verificar "Constructora Demo SA de CV" --rfc CDE190101AA1',
            "glosador listas verificar --input lote_contrapartes.json",
        ]),
    )
    def cmd_listas_verificar(
        ctx: typer.Context,
        nombre: str = typer.Argument("", help="Nombre o razon social a revisar."),
        rfc: str = typer.Option("", "--rfc", help="RFC de la persona fisica o moral."),
        alias: list[str] = typer.Option([], "--alias", help="Alias o denominacion alterna."),
        jurisdiccion: str = typer.Option("", "--jurisdiccion", help="Codigos ISO-2 separados por coma."),
        input: str = typer.Option("", "--input", help="JSON con lista de objetivos o {objetivos:[...]} o '-'."),
        umbral: float = typer.Option(0.78, "--umbral", help="Umbral fuzzy de nombres (0.50 a 1.00)."),
        fecha: str = typer.Option("", "--fecha", help="Fecha de referencia YYYY-MM-DD opcional."),
        format: str | None = typer.Option(None, "--format", help="Formato: json-min, json o text."),
        fields: str | None = typer.Option(None, "--fields", help="Llaves top-level separadas por coma."),
        out: Path | None = typer.Option(None, "--out", help="Guarda dictamen completo en disco."),
        raw: bool = typer.Option(False, "--raw", help="Devuelve envelope crudo del servidor MCP."),
    ) -> None:
        """Alias compatible hacia `revision_kyc` en Glosador MCP."""
        cmd_kyc_revisar(
            ctx=ctx,
            nombre=nombre,
            rfc=rfc,
            alias=alias,
            jurisdiccion=jurisdiccion,
            input=input,
            umbral=umbral,
            fecha=fecha,
            format=format,
            fields=fields,
            out=out,
            raw=raw,
        )


def mcp_command_schemas(exit_codes_doc: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Esquemas JSON progresivos para los comandos MCP de Glosador."""
    return {
        "ley buscar": {
            "cmd": "ley buscar",
            "local_only": False,
            "write": False,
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
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "ley estructura": {
            "cmd": "ley estructura",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {"doc_id": {"type": "string"}},
                "required": ["doc_id"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "ley leer": {
            "cmd": "ley leer",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "doc_id": {"type": "string"},
                    "art": {"type": "string"},
                    "fraccion": {"type": "string"},
                    "inciso": {"type": "string"},
                    "apartado": {"type": "string"},
                    "extracto": {"type": "string"},
                },
                "required": ["doc_id", "art"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "ley leer-batch": {
            "cmd": "ley leer-batch",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "refs": {"type": "array", "items": {"type": "string"}},
                    "consultas": {"type": "array", "maxItems": 30},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "dof consultar": {
            "cmd": "dof consultar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "fecha": {"type": "string"},
                    "anio": {"type": "string"},
                    "dias": {"type": "integer"},
                    "tipo": {"type": "string"},
                    "entidad": {"type": "string"},
                    "instrumento": {"type": "string"},
                    "unidad": {"type": "string"},
                    "pub_id": {"type": "string"},
                    "extracto": {"type": "string"},
                    "completo": {"type": "boolean", "default": False},
                    "offset": {"type": "integer", "default": 0},
                    "limit": {"type": "integer", "default": 5},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "dof consultar-batch": {
            "cmd": "dof consultar-batch",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {"consultas": {"type": "array", "maxItems": 20}},
                "required": ["consultas"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "juris consultar": {
            "cmd": "juris consultar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "registro": {"type": "string"},
                    "doc": {"type": "string"},
                    "art": {"type": "string"},
                    "materia": {"type": "string"},
                    "tipo": {"type": "string", "enum": ["jurisprudencia", "aislada"]},
                    "epoca": {"type": "string"},
                    "dias": {"type": "integer"},
                    "incluir_historicas": {"type": "boolean", "default": False},
                    "modo_rapido": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 5},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "biblioteca consultar": {
            "cmd": "biblioteca consultar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "recurso": {"type": "string", "enum": sorted(_BIBLIOTECA_RECURSOS)},
                    "carpeta": {"type": "string"},
                    "nota": {"type": "string"},
                    "q": {"type": "string"},
                    "vista": {"type": "string", "enum": sorted(_BIBLIOTECA_VISTAS)},
                    "incluir_vigencia": {"type": "boolean", "default": False},
                    "offset": {"type": "integer", "default": 0},
                    "limit": {"type": "integer", "default": 25},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "biblioteca gestionar": {
            "cmd": "biblioteca gestionar",
            "local_only": False,
            "write": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "accion": {"type": "string", "enum": sorted(_BIBLIOTECA_ACTIONS)},
                    "carpeta": {"type": "string"},
                    "doc_ids": {"type": "array"},
                    "nota": {"type": "string"},
                    "titulo": {"type": "string"},
                    "contenido_md": {"type": "string"},
                    "base_version": {"type": "integer"},
                    "dry_run": {"type": "boolean", "default": False},
                },
                "required": ["accion"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "radar consultar": {
            "cmd": "radar consultar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "solo_no_vistas": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 25},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "radar gestionar": {
            "cmd": "radar gestionar",
            "local_only": False,
            "write": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "accion": {"type": "string", "enum": sorted(_RADAR_ACTIONS)},
                    "regla_id": {"type": "integer"},
                    "match_id": {"type": "integer"},
                    "nombre": {"type": "string"},
                    "palabra_clave": {"type": "string"},
                    "autoridad": {"type": "string"},
                    "tipo": {"type": "string"},
                    "seccion": {"type": "string"},
                    "firmante": {"type": "string"},
                    "prioridad": {"type": "string"},
                },
                "required": ["accion"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "cuenta planes": {
            "cmd": "cuenta planes",
            "local_only": False,
            "write": False,
            "input_schema": {"type": "object", "properties": {}},
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "feedback enviar": {
            "cmd": "feedback enviar",
            "local_only": False,
            "write": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "feedback_type": {"type": "string", "enum": sorted(_FEEDBACK_TYPES)},
                    "tool": {"type": "string"},
                    "comment": {"type": "string"},
                    "expected": {"type": "string"},
                    "query": {"type": "string"},
                    "result_id": {"type": "string"},
                    "request_id": {"type": "string"},
                },
                "required": ["feedback_type"],
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "kyc revisar": {
            "cmd": "kyc revisar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "nombre": {"type": "string"},
                    "rfc": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "jurisdicciones": {"type": "array", "items": {"type": "string"}},
                    "objetivos": {"type": "array"},
                    "umbral": {"type": "number", "default": 0.78},
                    "fecha": {"type": "string"},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
        "listas verificar": {
            "cmd": "listas verificar",
            "local_only": False,
            "write": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "nombre": {"type": "string"},
                    "rfc": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "jurisdicciones": {"type": "array", "items": {"type": "string"}},
                    "objetivos": {"type": "array"},
                    "umbral": {"type": "number", "default": 0.78},
                    "fecha": {"type": "string"},
                },
            },
            "output_schema": {"type": "object"},
            "exit_codes": exit_codes_doc,
        },
    }
