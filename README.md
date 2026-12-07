# `glosador-cli` (`glosador` `v0.2.0`)

CLI compacto para agentes de IA y auditores, construido sobre un **motor determinista local** (`lex_core`) de cumplimiento inmobiliario mexicano (**0 llamadas de red y 0 PII hacia la nube** en todo el vertical `compliance`) más consulta abierta opcional al corpus vivo de Glosador (`ley` y `dof`).

> **Advertencia jurídica**: herramienta auxiliar determinista. Todos los dictámenes devuelven `"hso": true` (*Human Sign-Off*) y `"fund"` verificables; no sustituyen asesoría legal ni la firma/presentación de avisos bajo responsabilidad del sujeto obligado.

---

## 1. Instalación rápida

Requiere **Python `>= 3.12`**.

### Con `uv` (recomendado)

```bash
uv venv
uv pip install -e ".[dev]"
# O global en tu PATH para cualquier agente/carpeta:
uv tool install .
```

### Con `pip` estándar

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
```

Verifica la instalación y diagnóstico local ejecutando:

```bash
glosador doctor
glosador install-skill --target agents
glosador --version
glosador schema
```

`glosador doctor` valida en 100 % offline la versión de Python/CLI, perfil activo (o modo *zero-config*), vigencia e integridad `SHA-256` del Rulepack, estado de watchlists y presencia de API key sin exponer secretos. `glosador --version` (o `-V`) imprime JSON compacto con `"version": "0.2.0"` y el `rulepack` activo.

### Primer uso con perfiles locales aislados (opcional)

Por defecto el CLI funciona en modo *zero-config*. Si operas más de un despacho o entorno, crea perfiles aislados bajo `GLOSADOR_HOME` (default `~/.glosador`):

```bash
glosador profile init despacho_a --stance conservadora --watchlists-mode auto
glosador profile show
glosador profile use despacho_a
glosador --profile despacho_a compliance check-crm --input examples/crm_clientes_dificiles.json
```

> **Política de secretos en disco**: `profile.json` solo guarda preferencias y el **nombre** de variable en `--api-key-env` (por ejemplo `GLOSADOR_API_KEY`); rechaza secretos literales (`glosador_sk_*`) y rutas con *traversal*. Cada perfil aísla su propio archivo `watchlists/latest.json` al usar `glosador sync lists`.

---

## 2. Arquitectura y reglas de salida para agentes

1. **Capa local (`glosador compliance ...`)**: usa paquetes de reglas autocontenidos (`src/lex_core/rulepacks/inmobiliario-mx/2026.12.01/`) con parámetros (`UMA 2026` = `$117.31 MXN`, umbral `8,025 UMA` = `$941,412.75 MXN`), vigencia bitemporal (`[vigencia_inicio, vigencia_fin)`), artículos congelados en `corpus/` con verificación `SHA-256` e índices de listas en `watchlists/`.
2. **Capa abierta (`glosador ley | dof | juris | biblioteca | radar | cuenta | feedback`, `sync`)**: única capa que usa red (`httpx` cargado bajo demanda) hacia `https://mcp.glosador.com.mx/mcp` mediante `GLOSADOR_API_KEY` (entorno o `.env`). Podan campos pesados (`embedding_v1`, `raw_json`, texto de 119 KB en índice), reintentan `1` vez solo en lecturas transitorias (`0` en escrituras) y permiten `--raw` si se requiere el JSON íntegro del servidor.
3. **Ayuda, formato y recorte de contexto**:
   - Todo comando y subcomando soporta `-h` y `--help` con descripción, opciones, ejemplos y códigos de salida; invocar `glosador` o cualquier grupo (`profile`, `compliance`, `sync`, `ley`, `dof`, `juris`, `biblioteca`, `radar`, `cuenta`, `feedback`) sin subcomando imprime su ayuda con salida `0`.
   - Fuera de TTY emite `json-min` en una sola línea sin códigos ANSI; en TTY emite `json` legible; para lectura humana en consola usa `--format text` (o `--default-format text` en tu perfil).
   - Banderas transversales: `--profile <nombre>` (sobreescribe `GLOSADOR_PROFILE` y perfil activo), `--format json-min|json|text`, `--fields k1,k2`, `--limit N`, `--out archivo.json` (guarda el dictamen completo en disco y devuelve recibo compacto en `stdout`), `--structured` (conserva `content_contract`/`content`/`citable` para Tlacuilo podando vectores), `--raw` (en comandos remotos), `--rulepack <ruta>` e `--input -` para leer desde `stdin`.
   - Para que cualquier agente de IA local descubra el CLI automáticamente, instala la skill con `glosador install-skill` (soporta `--target agents|claude|codex|cursor`, `--dest` y `--print`).

Para la arquitectura técnica detallada basada en el código fuente, consulta [`docs/ARQUITECTURA.md`](./docs/ARQUITECTURA.md).

---

## 3. Comandos disponibles

### Autenticación OAuth en navegador o vía API Key

```bash
# 1) Inicio de sesión interactivo (abre navegador con PKCE S256 y RFC 8252):
glosador auth login
glosador auth login --write   # incluye scope mcp.write
glosador auth status
glosador auth logout

# 2) Entornos headless/CI/CRM: definir GLOSADOR_API_KEY (entorno o .env).
```

```bash
glosador doctor
glosador install-skill --target agents
glosador --version
glosador schema
glosador schema compliance check-tx
glosador profile init despacho_a --stance conservadora --watchlists-mode auto
glosador profile list
glosador profile show
glosador profile use despacho_a
```

### Vertical local `compliance` (sin red, sin PII)

| Comando | Qué evalúa | Ejemplo |
| :--- | :--- | :--- |
| `glosador compliance cite [ref \| --list]` | Lee artículos congelados en `corpus/` del Rulepack y valida su `SHA-256` (`< 5 ms`). | `glosador compliance cite lfpiorpi:32` |
| `glosador compliance rulepack-verify [--fecha YYYY-MM-DD]` | Verifica vigencia bitemporal (`[vigencia_inicio, vigencia_fin)`) e integridad `SHA-256` de `corpus/`. | `glosador compliance rulepack-verify --fecha 2026-12-05` |
| `glosador compliance check-tx --input <json>` | Umbral LFPIORPI `8,025 UMA` (`$941,412.75 MXN`), acumulación móvil de `6` meses y tope de efectivo (`Art. 32`). | `glosador compliance check-tx --input examples/tx_apartado.json` |
| `glosador compliance check-fiscal --input <json>` | Prorrateo de IVA (`casa habitación` exenta vs. `comercial` o `condo-hotel` al `16%` con `--stance conservadora\|literal`) y umbrales de efectivo LISR (`$2,000.00 MXN` deducibilidad, `$100,000.00 MXN` informativa). | `glosador compliance check-fiscal --input examples/tx_fiscal_mixto.json --stance conservadora` |
| `glosador compliance check-screen --input <json>` | Cruce local exacto (RFC/nombre) y aproximado (*fuzzy*, umbral por defecto `0.78`) contra `SAT_69B`, `SAT_49_BIS`, `SAT_69B_BIS`, `SAT_69`, `OFAC_SLS`, `ONU_UNSC`, `PDN_S3S`, `PDN_S3P`, `WORLD_BANK` y `GAFI_REFIPRE`. Acepta un `ScreenTarget` o un lote CRM. | `glosador compliance check-screen --input examples/crm_clientes_dificiles.json` |
| `glosador compliance check-bc --input <json>` | Resolución de Beneficiario Controlador en cadenas societarias y fideicomisos (`> 15%` CFF vs. `> 25%` LFPIORPI), con `--stance conservadora\|literal` y emisión de `forks[]`. | `glosador compliance check-bc --input examples/bc_cli02.json --stance conservadora` |
| `glosador compliance check-crm --input <json>` | Auditoría unificada de lote CRM (PLD + Fiscal + Listas + `bc_graph`) aplicando **Patrón Semáforo Opaco** (`Art. 38 LFPIORPI`: `public_gate` vs. `compliance_channel`). | `glosador compliance check-crm --input examples/crm_clientes_dificiles.json` |
| `glosador compliance check-nom247 --input <json>` | Valida requisitos `NOM-247-SE-2021` / `LFPC` (desglose de costos, RPCA en preventa, licencia, carta de derechos, aviso y retracto `5` días) y emite `evidence_sha256` local. | `glosador compliance check-nom247 --input examples/nom247_apartado.json` |
| `glosador compliance check-privacidad --input <json>` | Valida cumplimiento `LFPDPPP` / `RLFPDPPP` (aviso previo, consentimiento expreso patrimonial, transferencia notarial/autoridad, mecanismo ARCO y revisión humana). | `glosador compliance check-privacidad --input examples/privacidad_kyc.json` |

### Sincronización de listas externas (`sync lists`)

```bash
glosador sync lists --source <ruta_o_url> [--sha256 <hash>]
```

Copia (desde ruta local) o descarga (desde URL HTTPS) y verifica por `SHA-256` el corte firmado `glosador.watchlist_snapshot.v1` generado por el proyecto separado `glosador-listas` (SAT, OFAC, ONU, PDN y Banco Mundial) para dejarlo listo en local (por defecto `~/.glosador/watchlists/latest.json`, configurable con `--dest`) sin exponer PII de tus clientes al exterior.

### Búsqueda e investigación jurídica en Glosador (MCP, requiere `GLOSADOR_API_KEY`)

Cubre las **12 herramientas** publicadas por `https://mcp.glosador.com.mx/mcp`:

```bash
# Legislación (búsqueda, índice estructural compacto, lectura puntual y lote de hasta 30)
glosador ley buscar "LFPIORPI" --limit 5
glosador ley estructura lfpiorpi
glosador ley leer lfpiorpi --art 32 --fraccion I
glosador ley leer-batch lfpiorpi:32 cff:69-B:I

# Diario Oficial de la Federación
glosador dof consultar "UMA 2026" --fecha 2026-01-01..2026-12-31
glosador dof consultar --pub-id gJ2kbEkqt5vBvmBiebg --completo
glosador dof consultar-batch --input lote_dof.json

# Jurisprudencia y tesis aisladas del SJF
glosador juris consultar "beneficiario controlador" --limit 5
glosador juris consultar --registro 2032415
glosador juris consultar --doc cff --art 69-B

# Biblioteca privada y Radar Legal (escrituras requieren scope mcp.write)
glosador biblioteca consultar --recurso carpetas
glosador biblioteca gestionar crear_carpeta --carpeta "Amparo" --dry-run
glosador radar consultar --solo-no-vistas
glosador radar gestionar crear --nombre "UMA SHCP" --autoridad SHCP --palabra-clave "UMA"

# Planes, cuotas y reportes de calidad o sugerencias
glosador cuenta planes
glosador feedback enviar missing_result --tool ley_buscar --query "NMX-R-025"
glosador feedback enviar sugerencia --comment "Agregar filtro por vigencia"
```

---

## 4. Códigos de salida (`ExitCode`)

| Código | Constante | Significado |
| :---: | :--- | :--- |
| `0` | `OK` | Operación o consulta limpia (`ok: true`, `sev: "INFO"`). |
| `2` | `ALERT` | Alerta preventiva (`sev: "WARN"`) o bloqueo normativo (`sev: "BLOCK"`). Revisar `code`, `fund[]`, `act[]` y `forks[]`. |
| `3` | `INVALID_INPUT` | JSON malformado, esquema Pydantic inválido, error de uso de CLI (opción faltante, bandera/comando desconocido) o archivo inexistente. |
| `4` | `RULEPACK_STALE` | La `fecha` evaluada está fuera de `[vigencia_inicio, vigencia_fin)` del Rulepack (*tempus regit actum*). |
| `5` | `AUTH_ERROR` | Falta `GLOSADOR_API_KEY`, token rechazado o límite de plan en consulta abierta (`ley`/`dof`). |
| `6` | `SOURCE_UNVERIFIABLE` | Fuente remota inalcanzable, documento no citable o integridad `SHA-256` rota en `corpus/`. |

---

## 5. Ejemplos incluidos en `examples/`

- [`examples/tx_apartado.json`](./examples/tx_apartado.json): pago de `$450,000.00 MXN` acumulado con un pago previo de `$500,000.00 MXN` dentro de `6` meses (`$950,000.00 MXN >= $941,412.75 MXN` → dispara `PLD_ACUMULACION_6M`, código de salida `2`).
- [`examples/tx_fiscal_mixto.json`](./examples/tx_fiscal_mixto.json): operación mixta terreno + construcción habitacional + construcción comercial con efectivo de `$50,000.00 MXN` para evaluar prorrateo de IVA y tope de deducibilidad en efectivo (`check-fiscal`).
- [`examples/bc_cli02.json`](./examples/bc_cli02.json): grafo societario con fideicomiso en zona restringida (`FIDEI_404`), vehículos en BVI y Delaware y `4` personas físicas con `25%` cada una (grupo familiar) para evaluar Beneficiario Controlador y bifurcación `CFF` (`> 15%`) vs. `LFPIORPI` (`> 25%`) (`check-bc`).
- [`examples/nom247_apartado.json`](./examples/nom247_apartado.json): preventa habitacional por `$6,500,000.00 MXN` (`185.5 m2`) sin folio RPCA ni cláusula de retracto de `5` días hábiles para validar `NOM-247-SE-2021` / `LFPC` y emisión de `evidence_sha256` (`check-nom247`).
- [`examples/privacidad_kyc.json`](./examples/privacidad_kyc.json): expediente KYC con datos patrimoniales sin consentimiento expreso (`consentimiento_expreso_patrimonial: false`) para validar `LFPDPPP` / `RLFPDPPP` (`check-privacidad`).
- [`examples/crm_clientes_dificiles.json`](./examples/crm_clientes_dificiles.json): catálogo de `10` prospectos **100 % ficticios** (`CLI-01` a `CLI-10`) que ejercitan los 7 canarios interpretativos (`C-01` a `C-07`), listas SAT/OFAC/PDN/Banco Mundial, fideicomisos en zona restringida, `USDC` y un control negativo (`CLI-10`).

---

## 6. Ejecución de pruebas (`pytest`)

La suite de pruebas locales bloquea sockets de red para garantizar aislamiento total en `compliance` y `lex_core`:

```bash
pytest
```

La prueba de integración en vivo [`tests/test_live_glosador.py`](./tests/test_live_glosador.py) se ejecuta automáticamente si `GLOSADOR_API_KEY` está definida en el entorno o en `.env` local (y se omite si no existe); para definirla en sesión:

```bash
# PowerShell
$env:GLOSADOR_API_KEY="tu_api_key"
pytest
```

Para detalles de diseño y arquitectura consulta [`docs/ARQUITECTURA.md`](./docs/ARQUITECTURA.md), [`docs/MAPA_CLI_Y_RULEPACKS.md`](./docs/MAPA_CLI_Y_RULEPACKS.md) y [`docs/HANDOFF_GLOSADOR_LISTAS_KYC.md`](./docs/HANDOFF_GLOSADOR_LISTAS_KYC.md).
