# Arquitectura de `glosador-cli` (`v0.2.0`)

Documento técnico basado estrictamente en el código implementado en este repositorio (`GlosadorMX/glosador-cli`).

---

## 1. Visión general, capas y flujo de ejecución

`glosador-cli` separa de forma estricta la **puerta de entrada CLI** (`src/glosador_cli`) del **motor determinista de dominio** (`src/lex_core`):

- **`src/lex_core`**: librería pura en Python 3.11+ + Pydantic v2 + `cryptography>=50.0` (FIPS 204 `ML-DSA` + `Ed25519` + `SHA-384`) + biblioteca estándar (`decimal`, `difflib`, `hashlib`, `json`, `unicodedata`). **No importa `httpx`, `socket` ni `glosador_cli`**, y puede reutilizarse directamente desde otros adaptadores (Sidecar HTTP, REST, MCP o WebApp) sin divergencia lógica.
- **`src/glosador_cli`**: interfaz oficial **Glosador CLI** en Typer (`_GlosadorGroup` sobre `typer.core.TyperGroup`) que gestiona descubrimiento progresivo (`schema`), verificación criptográfica offline (`verify-cert`), ayuda (`-h`/`--help`), recorte de contexto (`contract.py`), carga bajo demanda de `mcp_client.py` y códigos de salida estrictos (`ExitCode`).

```mermaid
flowchart TB
    IN["Usuario o Agente IA (--profile opcional)"] --> GRP["_GlosadorGroup (app.py: -h/--help, --version, UsageError -> exit 3)"]
    GRP -->|"profile init|list|show|use"| PROF["Perfiles locales (profiles.py -> GLOSADOR_HOME/profiles/<name>/, 0 secretos)"]
    GRP -->|"auth login|status|logout"| AUTH["OAuth 2.1 PKCE S256 + RFC 8252 (auth.py -> GLOSADOR_HOME/auth/)"]
    GRP -->|"doctor"| DOC["Diagnostico local (CLI, Python, perfil, Rulepack SHA-256, API key bool)"]
    GRP -->|"schema [cmd]"| SCH["Descubrimiento progresivo (_command_schemas)"]
    GRP -->|"compliance ..."| LOCAL["Capa Local 100% offline (0 red, 0 httpx, 0 PII)"]
    GRP -->|"sync lists"| SYNC["Sincronizacion de snapshots (ruta local o HTTPS)"]
    GRP -->|"ley | dof | juris | biblioteca | radar | cuenta | feedback"| CLOUD["Capa Nube: mcp_commands.py -> mcp_client.py (httpx diferido, 1 retry solo lecturas)"]

    PROF -.->|"defaults + watchlists aisladas"| LOCAL
    PROF -.->|"api_key_env + mcp_url"| CLOUD
    LOCAL --> CORE["lex_core (compliance, screening, beneficial_owner, crm_audit, nom247_privacidad)"]
    CORE --> BUNDLE["Bundle inmutable inmobiliario-mx/2026.12.01/ (params, 21 corpus/*.json, watchlists)"]
    CORE --> OUT["contract.emit(): json-min no-TTY, --fields, --limit, --out -> ExitCode 0/2/3/4/6"]
    SYNC -->|"Valida schema_version + SHA-256"| DEST["GLOSADOR_HOME/profiles/<name>/watchlists/latest.json o watchlists/latest.json"]
    CLOUD -->|"Streamable HTTP JSON-RPC + SSE (timeout 30s/45s)"| MCP["https://mcp.glosador.com.mx/mcp"]
    MCP --> OUT2["Normalizadores compactos, --structured (Tlacuilo) o --raw -> ExitCode 0/3/5/6"]
```

---

## 2. Inventario real de comandos y módulos

Raíz (`glosador`), 11 grupos (`profile`, `auth`, `compliance`, `sync`, `ley`, `dof`, `juris`, `biblioteca`, `radar`, `cuenta`, `feedback`) y 33 comandos hoja (`doctor`, `install-skill`, `schema` + 30 subcomandos) implementados en [src/glosador_cli/app.py](../src/glosador_cli/app.py) y [src/glosador_cli/mcp_commands.py](../src/glosador_cli/mcp_commands.py):

| Comando CLI | Red / API Key | Función CLI | Motor / Módulo destino |
| :--- | :--- | :--- | :--- |
| `glosador` / `-V` / `--version` | No / No | `_root_callback`, `_version_callback` | `glosador_cli.__version__`, `DEFAULT_VERSION` |
| `glosador doctor` | No / No | `cmd_doctor` | `profiles.py` + `verify_rulepack_bundle` + `check_api_key_configured` |
| `glosador install-skill` | No / No | `cmd_install_skill` | Copia `SKILL.md` a `.agents`/`.claude`/`.codex`/`.cursor` |
| `glosador schema [cmd...]` | No / No | `cmd_schema` | `_command_schemas()` + `mcp_command_schemas()` |
| `glosador profile init\|list\|show\|use` | No / No | `cmd_profile_*` | `glosador_cli.profiles` (`UserProfile`, `GLOSADOR_HOME`) |
| `glosador auth login\|status\|logout` | Sí en `login`/`logout` | `cmd_auth_*` | `glosador_cli.auth` (PKCE `S256` + RFC 8252 loopback) |
| `glosador compliance check-tx` | No / No | `cmd_check_tx` | `lex_core.compliance.check_tx` (`TxInput`) |
| `glosador compliance check-fiscal` | No / No | `cmd_check_fiscal` | `lex_core.compliance.check_fiscal` (`FiscalInput`) |
| `glosador compliance cite` | No / No | `cmd_compliance_cite` | `lex_core.rulepack.list_corpus_refs` / `load_corpus_entry` |
| `glosador compliance check-screen` | No / No | `cmd_check_screen` | `lex_core.screening.screen_target` / `extract_targets_from_crm` |
| `glosador compliance check-bc` | No / No | `cmd_check_bc` | `lex_core.beneficial_owner.check_bc` (`BcInput`) |
| `glosador compliance check-crm` | No / No | `cmd_check_crm` | `lex_core.crm_audit.evaluate_crm_batch` |
| `glosador compliance check-nom247` | No / No | `cmd_check_nom247` | `lex_core.nom247_privacidad.check_nom247` (`Nom247Input`) |
| `glosador compliance check-privacidad` | No / No | `cmd_check_privacidad` | `lex_core.nom247_privacidad.check_privacidad` (`PrivacidadInput`) |
| `glosador compliance rulepack-verify` | No / No | `cmd_rulepack_verify` | `lex_core.rulepack.verify_rulepack_bundle` |
| `glosador sync lists` | Solo si `--source` es `http(s)://` | `cmd_sync_lists` | Lectura local o `httpx.get` + validación `SHA-256` |
| `glosador ley buscar\|estructura\|leer\|leer-batch` | Sí / Sí | `mcp_commands.py` | `mcp_client.GlosadorMcpClient` + `normalize_ley_*` |
| `glosador dof consultar\|consultar-batch` | Sí / Sí | `mcp_commands.py` | `mcp_client.GlosadorMcpClient` + `normalize_dof_*` |
| `glosador juris consultar` | Sí / Sí | `cmd_juris_consultar` | `mcp_client.GlosadorMcpClient` + `normalize_jurisprudencia_consultar` |
| `glosador biblioteca consultar\|gestionar` | Sí / Sí (`mcp.write` en `gestionar`) | `cmd_biblioteca_*` | `mcp_client.GlosadorMcpClient` + `normalize_biblioteca_*` |
| `glosador radar consultar\|gestionar` | Sí / Sí (`mcp.write` en `gestionar`) | `cmd_radar_*` | `mcp_client.GlosadorMcpClient` + `normalize_radar_*` |
| `glosador cuenta planes` | Sí / Sí | `cmd_cuenta_planes` | `mcp_client.GlosadorMcpClient` + `normalize_cuenta_planes` |
| `glosador feedback enviar` | Sí / Sí | `cmd_feedback_enviar` | `mcp_client.GlosadorMcpClient` + `normalize_feedback` |

Módulos complementarios:
- [src/glosador_cli/auth.py](../src/glosador_cli/auth.py): cliente OAuth 2.1 nativo (PKCE `S256` + loopback RFC 8252, auto-refresh y revocación), aislando tokens en `<GLOSADOR_HOME>/auth/<perfil>.json` fuera de `profile.json`.
- [src/glosador_cli/tlacuilo_bridge.py](../src/glosador_cli/tlacuilo_bridge.py): puente sin shell (`shell=False`) con lista blanca estricta para invocación desde Tlacuilo con `--structured`.
- [src/glosador_cli/mcp_client.py](../src/glosador_cli/mcp_client.py): cliente MCP Streamable HTTP (`30s` / `45s` batch), `1` reintento ante fallos transitorios solo en `read_only=True` (`0` en escrituras), mapeo de cuota/`scope` a `AuthError` (`5`) vs. red/unidad no citable a `SourceUnverifiableError` (`6`), y normalizadores que podan `embedding_v1`, `search_vector`, `rubro_vector` y `raw_json`.
- [src/glosador_cli/profiles.py](../src/glosador_cli/profiles.py): `UserProfile`, `GLOSADOR_HOME`, validación anti-*traversal* (`^[a-z0-9][a-z0-9_-]{0,31}$`), aislamiento por perfil y rechazo estricto de secretos literales en `api_key_env`.
- [src/glosador_cli/contract.py](../src/glosador_cli/contract.py): `ExitCode`, `ensure_utf8_stdio`, `resolve_format`, `apply_fields_and_limit`, `emit`, `emit_error`.
- [src/lex_core/models.py](../src/lex_core/models.py): modelos Pydantic v2 (`Decimal` para montos y participaciones), `Dictamen`, `InterpretiveFork`, `CorpusEntry`, `WatchlistMatch`.
- [src/glosador_cli/modules/\_\_init\_\_.py](../src/glosador_cli/modules/__init__.py): espacio reservado para módulos futuros (`firm` y plugins).

---

## 3. Motor KYC `lex_core.screening`

Implementado en [src/lex_core/screening.py](../src/lex_core/screening.py) sin dependencias externas ni acceso a red:

1. **Normalización (`normalize_name`, `normalize_rfc`)**: elimina acentos vía NFD, pasa a minúsculas, remueve signos de puntuación y descarta partículas de ruido societario/honoríficos (`_NOISE_TOKENS`: `sa`, `de`, `cv`, `sapi`, `srl`, `ltd`, `llc`, `inc`, `lic`, `don`, `dona`, `baron`, `condesa`, `lord`, etc.).
2. **Similitud híbrida (`name_similarity`)**: combina `difflib.SequenceMatcher` directo, `SequenceMatcher` sobre tokens ordenados alfabéticamente y cobertura de intersección de tokens (`0.9 * overlap` cuando hay al menos `2` tokens comunes) para detectar iniciales o segundos nombres omitidos sin elevar falsos positivos.
3. **Resolución en `screen_target`**:
   - Recolecta candidatos (`_collect_candidates`): titular, `aliases[]` y `entidades_vinculadas[]`.
   - Evalúa cada entrada de la lista: `rfc_exact` (`1.0`), `name_exact` (`>= 0.999`) o `name_fuzzy` (`>= threshold`, default `0.78`).
   - Evalúa jurisdicciones del titular y vinculados (`_collect_jurisdictions`) contra `jurisdicciones_riesgo` (`GAFI_REFIPRE`).
4. **Clasificación y no rechazo automático por homonimia**:
   - Coincidencia exacta (`rfc_exact` o `name_exact`) en `_BLOCK_LISTS` (`SAT_69B`, `SAT_49_BIS`, `OFAC_SLS`, `ONU_UNSC`, `PDN_S3P`, `PDN_S3S`, `WORLD_BANK`) → `SCREEN_BLOCK_HIT` (`sev="BLOCK"`).
   - Coincidencia aproximada (`name_fuzzy`), jurisdicción de riesgo o `SAT_69_NO_LOCALIZADO` / `SAT_69B_BIS` → `SCREEN_REVIEW_HIT` (`sev="WARN"`), instruyendo verificación manual de homonimia.
   - Adaptador CRM (`extract_targets_from_crm`): adapta registros con `estructura_societaria` y `jurisdiccion_constitucion` para auditar lotes completos en `check-screen` y `check-crm`.

---

## 4. Rulepacks autocontenidos, `corpus/` y snapshots de listas

El bundle activo vive embebido en `src/lex_core/rulepacks/inmobiliario-mx/2026.12.01/`:

- `manifest.json`: declara `version` (`"2026.12.01"`), `domain` (`"inmobiliario-mx"`), vigencia bitemporal (`2026-12-01` a `2027-02-01`), `params_file`, `watchlists_file` y `corpus_index` con **21 referencias congeladas**.
- `params.json`: parámetros verificados (`uma_mxn: "117.31"`, `umbral_aviso_uma: 8025`, `tope_efectivo_inmuebles_uma: 8025`, `ventana_acumulacion_meses: 6`, `tasa_iva_general: "0.16"`, `efectivo_deducibilidad_mxn: "2000.00"`, `efectivo_informativa_mxn: "100000.00"`) y sus `Fundamento` con `corpus_ref`.
- `corpus/`: subcarpetas por instrumento (`lfpiorpi/`, `cff/`, `lfpc/`, `lfpdppp/`, `liva/`, `lisr/`, `nom_247/`, `dof/`). Cada JSON guarda `{ref, doc, art, dof, url, sha256, txt}`. Al leer (`load_corpus_entry`) o verificar (`verify_rulepack_bundle`), se recalcula `SHA-256` sobre `txt`; cualquier alteración falla con `CORPUS_CORRUPT` (exit `6`).
- `watchlists/demo_watchlists.json`: índice sintético de prueba (`8` entradas + `3` jurisdicciones) incluido por defecto.
- **Snapshots externos (`glosador.watchlist_snapshot.v1`)**: `glosador sync lists` valida JSON, `schema_version`, presencia de `entries[]` y `SHA-256` antes de escribir en `~/.glosador/watchlists/latest.json` (o `--dest`). Con `--watchlists auto`, `load_watchlist_bundle` usa `~/.glosador/watchlists/latest.json` si existe, o cae al fixture de demostración.
- **Vigencia bitemporal (*tempus regit actum*)**: `assert_vigente` exige `vigencia_inicio <= fecha < vigencia_fin`; fuera de rango lanza `RulepackStaleError` y el CLI responde `RULEPACK_STALE` (exit `4`).

---

## 5. Operación offline/local, límites de red y manejo de datos (PII)

- **Cero PII hacia la nube**: ningún comando bajo `glosador compliance`, `glosador profile` o `glosador doctor` realiza llamadas de red ni carga `httpx` o `glosador_cli.mcp_client` (importación diferida exclusiva en `_call_glosador_mcp` y en URLs HTTP de `sync lists`). Probado en `pytest` parcheando `socket.socket` para lanzar `RuntimeError` y validando `"httpx" not in sys.modules`.
- **Aislamiento local por perfil (`GLOSADOR_HOME`)**: cada perfil vive en `<GLOSADOR_HOME>/profiles/<name>/` (por defecto `~/.glosador/profiles/<name>/`) con su propio `profile.json` y su cache aislado `watchlists/latest.json`. El modo *zero-config* sigue intacto cuando no hay perfil activo. `profile.json` guarda únicamente preferencias (`stance`, `watchlists_mode`, `rulepack_path`, `mcp_url`) y el **nombre** de variable `api_key_env` (rechazando valores tipo `glosador_sk_*` o *path traversal*), nunca credenciales ni PII.
- **Patrón Semáforo Opaco (`Art. 38 LFPIORPI`)**: `evaluate_crm_batch` (`crm_audit.py`) separa `public_gate` (`ALLOWED`/`REVIEW`/`BLOCKED` con mensajes genéricos sin términos de listas como `OFAC`, `69-B` o `PDN`) de `compliance_channel` (`codes`, `listas`, `forks`, `fund_refs`).
- **Redacción de credenciales**: `mcp_client.py` aplica `_REDACT_RE` sobre errores HTTP o de transporte para enmascarar tokens `Bearer`, lee la variable declarada por `api_key_env` en entorno o `.env` local (ignorable vía `GLOSADOR_NO_DOTENV=1`). `.env` está excluido en `.gitignore`.
- **Responsabilidad jurídica**: todo `Dictamen` incluye `hso: true` (`requires_human_signoff`), `rp` y `disclaimer`; la herramienta nunca custodia `e.firma` ni envía avisos al SAT/UIF.

---

## 6. Contrato de salida, ayuda y códigos de salida

- **Formato**: fuera de TTY, `resolve_format()` selecciona `json-min` (una línea compacta UTF-8 sin ANSI); en TTY selecciona `json` indentado; `--format text` (o `--default-format text` en perfil) renderiza artículos, tesis, listados y dictámenes para lectura humana en consola. `--format` inválido retorna JSON `INVALID_INPUT` con exit `3`.
- **Recorte de contexto**: `--fields` filtra llaves top-level, `--limit` recorta `items[]`, y `--out` guarda el JSON completo en disco emitiendo un recibo corto en `stdout`.
- **Ayuda y errores de uso**: raíz, los 11 grupos (`profile`, `auth`, `compliance`, `sync`, `ley`, `dof`, `juris`, `biblioteca`, `radar`, `cuenta`, `feedback`) y los 33 comandos hoja soportan `-h` y `--help` con ejemplos y códigos de salida. Invocar raíz o grupo sin subcomando imprime su ayuda y sale con `0`. `_GlosadorGroup.main()` intercepta `click_exceptions.UsageError` y fuerza salida `3` para evitar colisión con `ExitCode.ALERT` (`2`).
- **Exit codes**: `0` (`OK`), `2` (`ALERT`: `WARN`/`BLOCK`), `3` (`INVALID_INPUT`), `4` (`RULEPACK_STALE`), `5` (`AUTH_ERROR`), `6` (`SOURCE_UNVERIFIABLE`).

---

## 7. Pruebas y fixtures

- **Suite de pruebas (`tests/`)**:
  - `test_lex_core.py`: límites exactos de UMA (`8,024.99` vs `8,025.00`), ventana móvil 6M, tope efectivo Art. 32 / V Bis, prorrateo IVA y rulepack vencido.
  - `test_cli_contract.py`: `json-min` sin ANSI, `--fields`, `--out`, `schema` y códigos `0/2/3/4/5`.
  - `test_cli_help.py`: `-h` y `--help` sin truncamiento en raíz, 11 grupos y 33 comandos hoja, invocación vacía (`0`), errores de uso (`3`, nunca `2`), `--format` inválido (`3`) y `--stance` en `check-fiscal`.
  - `test_auth_and_tlacuilo_bridge.py`: flujo OAuth 2.1 loopback PKCE `S256` + refresh/revoke, `--structured` (`content_contract`), lista blanca `validate_tlacuilo_argv` y humo en vivo.
  - `test_usability.py`: `value` en `ley estructura`, limpieza de `materia`/HTML en `juris`, `--format text` y `install-skill` (`--print`, `--dest`, `--overwrite`, 0 red).
  - `test_mcp_commands.py`: cobertura de las 12 herramientas MCP, reintento en lectura vs. `0` en escritura, poda de vectores/bloats, `--raw`, clasificación `5`/`6` y validaciones de uso (`3`).
  - `test_profiles_and_doctor.py`: ciclo `profile init/list/show/use`, modo *zero-config*, rechazo de traversal/secretos literales, aislamiento entre despachos en `sync lists` + `check-screen`, herencia/sobreescritura de `stance`, `doctor` (`0`/`4`/`6`) y aislamiento de red/PII.
  - `test_pii_isolation.py`: bloqueo de `socket.socket` y ausencia de `httpx` en `compliance`.
  - `test_mcp_client.py`: Streamable HTTP JSON/SSE con `MockTransport`, redacción de secretos y reducción de tamaño vs. MCP crudo.
  - `test_crm_fixtures.py`: validación de los `10` clientes sintéticos de `crm_clientes_dificiles.json` contra `check_tx` y `check_fiscal`.
  - `test_screening_and_bc.py`: `cite` offline/SHA-256, `check-screen` por lote (RFC exacto, OFAC fuzzy, GAFI, control negativo `CLI-10`) y `check-bc` (`CLI-02` empate `25%`).
  - `test_crm_and_sync.py`: canario `C-07` condo-hotel, `check-crm` sin *tipping-off* y `sync lists` con validación `SHA-256`.
  - `test_nom247_privacidad_verify.py`: `check-nom247` (`evidence_sha256`), `check-privacidad`, `rulepack-verify` (`0`/`4`/`6` por alteración) y `--version`.
  - `test_live_glosador.py`: prueba en vivo contra `https://mcp.glosador.com.mx/mcp` (activa cuando `GLOSADOR_API_KEY` existe en entorno o `.env`).
- **Fixtures (`examples/`)**: `tx_apartado.json`, `tx_fiscal_mixto.json`, `bc_cli02.json`, `nom247_apartado.json`, `privacidad_kyc.json`, `crm_clientes_dificiles.json`.

---

## 8. Empaquetado y distribución

Definido en [pyproject.toml](../pyproject.toml):
- `name = "glosador-cli"`, `requires-python = ">=3.11"`, licencia `Apache-2.0`.
- Dependencias: `typer>=0.12`, `pydantic>=2.7`, `httpx>=0.27`, `cryptography>=50.0` (`dev = ["pytest>=8.0"]`).
- Build backend `hatchling` con `packages = ["src/lex_core", "src/glosador_cli"]`, empaquetando dentro del `.whl` los `21` JSON de `corpus/`, `watchlists/demo_watchlists.json` y `SKILL.md`.
- Entrypoint de consola: `glosador = "glosador_cli.app:main"`.

---

## 9. Puntos de extensión y componentes excluidos por diseño

- **Puntos de extensión**:
  - `src/glosador_cli/modules/`: directorio reservado para futuros módulos enchufables.
  - Nuevos bundles verticales bajo `src/lex_core/rulepacks/<dominio>/<version>/` o pasados vía `--rulepack`.
  - Cortes externos de listas cargados vía `glosador sync lists` + `--watchlists auto` o ruta explícita.
  - Importación directa de `lex_core` desde una API HTTP o MCP compartido.
- **Separados en la plataforma en la nube de Glosador** (fuera de este repositorio Open Source):
  - Módulo `firm` (gestión de despacho legal: `intake`, `draft`, `review`, `bundle`).
  - Custodia de llaves privadas de autoridad y emisión remota del Notario Ciego (`glosador.com.mx`).
  - Generador/validador XML XSD UIF (`Anexos 5-A`, `5-B`, `14`, `15`).
  - Pipelines de recolección periódica y publicación de cortes firmados de listas externas y parámetros oficiales.
  - Custodia de `e.firma` o presentación automática de avisos ante SAT/UIF.

---

## 10. Integración con servicios de cuenta en `glosador.com.mx`

La capa local resuelve **perfiles de trabajo aislados** (`profile init/list/show/use`), diagnóstico (`doctor`), verificación offline de certificados post-cuánticos (`verify-cert`), postura por defecto y cachés separados por despacho sin guardar credenciales en texto plano. La integración con servicios autenticados de `glosador.com.mx` sigue estos principios:

1. **Modelo de identidad y asientos**: ¿cuenta individual (`GLOSADOR_API_KEY` personal) o cuenta organizacional multiusuario (despacho con *seats*, roles admin/auditor/analista y rotación centralizada de llaves)?
2. **Flujo de autenticación CLI (`glosador auth login`)**: hoy no existe un endpoint público OAuth Device Authorization Flow (`RFC 8628`) ni revocación de tokens emitidos desde CLI; sin ese contrato del servidor, todo comando remoto sigue dependiendo de llaves creadas desde la WebApp e inyectadas por variable de entorno (`api_key_env`).
3. **Medición de plan y cuotas por vertical**: definir si la telemetría de uso en `ley`/`dof` se agrega por despacho o por usuario, manteniendo intacta la regla de **cero envío de PII o métricas de expedientes `compliance`** hacia la nube.
4. **Distribución y firma de Rulepacks**: cuando existan paquetes privados o verticales adicionales, definir firma `Ed25519` / Cloud KMS para verificar origen antes de instalar un Rulepack externo.
5. **MCP Streamable HTTP vs. API REST dedicada**: hoy conviene **mantener MCP como transporte único del CLI** para evitar deriva frente a las reglas de citabilidad, aliases y cuotas de `glosador/mcp/server.py`. Conviene exponer un wrapper HTTP REST *stateless* (`GET /api/v1/search/...`) únicamente cuando se requiera eliminar los 3 viajes HTTP del handshake MCP (`initialize` → `notifications/initialized` → `tools/call`), podar `embedding_v1`/`raw_json` en origen o habilitar caché HTTP/CDN y OpenAPI para integraciones externas de alto volumen.
