# Handoff: Proyecto `glosador-listas` y Verificador de Listas y KYC

> **Destinatario**: Sesión orquestadora encargada de construir el proyecto separado en Railway (`glosador-listas`) y exponer el **Verificador de Listas y KYC** en Glosador WebApp y Glosador MCP (`listas_verificar`).
> **Referencia base**: [MAPA_CLI_Y_RULEPACKS.md](./MAPA_CLI_Y_RULEPACKS.md) y `src/lex_core/screening.py`.

---

## 1. División de responsabilidades

| Frente | Responsable | Entregables |
| :--- | :--- | :--- |
| **`glosador-cli` (esta sesión)** | CLI y motor local determinista (`lex_core`) | Motor `lex_core.screening`, `compliance check-screen`, `compliance check-crm`, `sync lists` y `corpus/` offline congelado en el paquete de reglas (`0` red y `0` PII en ejecución). |
| **`glosador-listas` + WebApp + MCP (otra sesión)** | Infraestructura de listas externas y canales web/agente | Proyecto separado en Railway **`glosador-listas`** (tareas programadas / *crons* + publicación de cortes firmados), pestaña/módulo **"Verificador de Listas y KYC"** en Glosador WebApp y herramienta **`listas_verificar`** en Glosador MCP. |

**Principio rector**: CLI, WebApp y MCP no duplican lógica de cruce; los tres ejecutan el **mismo motor `lex_core.screening`** sobre cortes versionados con el contrato `glosador.watchlist_snapshot.v1`.

---

## 2. Arquitectura y crons en Railway (`glosador-listas`)

El servicio **`glosador-listas`** corre en un proyecto de Railway **totalmente aislado** del núcleo de Glosador (DOF, leyes y gacetas estatales) para que caídas, cambios de formato o límites de tasa de fuentes externas nunca bloqueen ni contaminen la ingesta normativa principal.

```mermaid
flowchart LR
    subgraph RAIL["Railway: glosador-listas (Proyecto Separado)"]
        direction TB
        C1["cron_sat_listas: 69-B, 49 Bis, 69-B Bis, 69"]
        C2["cron_ofac_sls: SLS API XML/CSV + deltas"]
        C3["cron_unsc_xml: ONU Consejo de Seguridad"]
        C4["cron_pdn_s3: SESNA S3S/S3P + SFP"]
        C5["cron_bm_gafi: Banco Mundial + GAFI/REFIPRE"]
        PUB["Publicador de corte: glosador.watchlist_snapshot.v1 + SHA-256"]
        C1 --> PUB
        C2 --> PUB
        C3 --> PUB
        C4 --> PUB
        C5 --> PUB
    end

    PUB -->|"glosador sync lists (descarga corte verificado)"| CLI["glosador-cli (check-screen / check-crm local)"]
    PUB -->|"Consumo interno en memoria"| WEB["Glosador WebApp: Verificador de Listas y KYC"]
    PUB -->|"Consumo interno en memoria"| MCP["Glosador MCP: listas_verificar"]
```

### Fuentes obligatorias por cron

| Cron | Fuente oficial | Identificadores de lista (`lista`) | Notas de extracción |
| :--- | :--- | :--- | :--- |
| **SAT (4 listas oficiales)** | Portal SAT + oficios nominales en DOF (`CFF` corte `09-04-2026`) | `SAT_69B`, `SAT_49_BIS`, `SAT_69B_BIS`, `SAT_69` (p. ej. `SAT_69_NO_LOCALIZADO`) | **1)** `CFF Art. 69-B` (EFOS: *presunto*, *definitivo*, *desvirtuado*, *sentencia_favorable*) vía CSV oficial SAT + oficios DOF. **2)** `CFF Art. 49 Bis fracc. X` (CFDIs falsos, reforma 2026) vía oficios nominales en el DOF (ej. `Oficio 500-05-...`) y portal SAT. **3)** `CFF Art. 69-B Bis` (transmisión indebida de pérdidas) vía DOF/SAT. **4)** `CFF Art. 69` duodécimo párrafo (no localizados, créditos firmes/exigibles, cancelados, condonados, sentencia firme) vía CSVs abiertos del SAT. |
| **OFAC SLS API** | Tesoro de EE. UU. (`https://sanctionslist.ofac.treas.gov/`) | `OFAC_SLS` | Consumo por `GET` de `SDN_ENHANCED.XML`, `CONSOLIDATED.XML`, CSV y **deltas** oficiales del *Sanctions List Service*. Preservar aliases en `aliases[]`. |
| **ONU Consejo de Seguridad** | *UNSC Consolidated List* (XML oficial) | `ONU_UNSC` | Lista consolidada de sanciones vinculantes en México; extraer nombre principal, aliases y número de referencia en `oficio_dof` / identificador oficial. |
| **PDN México + SFP** | SESNA Plataforma Digital Nacional (`S3S` y `S3P`) + SFP | `PDN_S3S`, `PDN_S3P` | API OpenAPI / datos abiertos JSON/CSV: servidores públicos sancionados (`S3S`) y particulares/constructoras sancionados (`S3P`). Conservar RFC cuando exista en `S3P`. |
| **Banco Mundial + GAFI/REFIPRE** | Lista pública de Empresas Inhabilitadas (*Debarred Firms*) + GAFI/REFIPRE (`LISR`) | `WORLD_BANK` + mapa `jurisdicciones_riesgo` | Empresas y proveedores inhabilitados por fraude o colusión (`WORLD_BANK`). Tabla compacta `< 40` jurisdicciones de alto riesgo / monitoreo (`GAFI` lista negra/gris + `REFIPRE` en `LISR`) en `jurisdicciones_riesgo` por código ISO-2 (`"PA"`, `"VG"`, `"CY"`, etc.). |

> **Nota sobre OpenSanctions**: `sanctions` + `peps` es útil en investigación (`CC BY-NC`), pero **requiere licencia comercial** en producción; no debe incluirse en cortes productivos sin licencia explícita o fuente oficial propia.

---

## 3. Contrato exacto `glosador.watchlist_snapshot.v1`

Todos los *crons* de `glosador-listas` convergen en un corte JSON inmutable y versionado que `glosador sync lists`, `compliance check-screen` y `compliance check-crm` consumen en local, y que WebApp/MCP cargan en memoria.

```json
{
  "schema_version": "glosador.watchlist_snapshot.v1",
  "version": "YYYY.MM.DD",
  "generated_at_cdmx": "YYYY-MM-DDTHH:MM:SS-06:00",
  "sha256": "<sha256_de_entries_canonico>",
  "sources": [
    {
      "lista": "SAT_69B",
      "count": 0,
      "fetched_at": "YYYY-MM-DDTHH:MM:SS-06:00",
      "source_url": "https://..."
    }
  ],
  "jurisdicciones_riesgo": {
    "PA": "GAFI / REFIPRE — descripcion breve",
    "VG": "REFIPRE Islas Virgenes Britanicas — descripcion breve"
  },
  "entries": [
    {
      "lista": "SAT_69B",
      "estatus": "definitivo",
      "rfc": "SFS26010169B",
      "nombre": "Servicios Integrales Fantasma del Sureste, S.A. de C.V.",
      "aliases": [],
      "oficio_dof": "500-05-2026-...",
      "fecha_dof": "YYYY-MM-DD",
      "fund_ref": "cff:69-B"
    }
  ]
}
```

### Reglas del contrato

1. **Integridad (`sha256`)**: SHA-256 hexadecimal en minúsculas calculado sobre `entries` serializado de forma canónica (`json.dumps(entries, ensure_ascii=False, separators=(",", ":"), sort_keys=True)` en UTF-8). `glosador sync lists` rechaza cualquier corte cuyo hash no coincida.
2. **Hora oficial**: `generated_at_cdmx` y `fetched_at` siempre en hora de la Ciudad de México (nunca UTC/`Z` hacia usuarios ni reportes).
3. **Valores de `fund_ref` reconocidos por `lex_core.screening._FUND_CATALOG`**:
   - `"cff:69-B"` → `CFF Art. 69-B` (DOF `09-04-2026`)
   - `"cff:69-B_Bis"` → `CFF Art. 69-B Bis` (DOF `09-04-2026`)
   - `"cff:49_Bis"` → `CFF Art. 49 Bis fracc. X` (DOF `09-04-2026`)
   - `"cff:69"` → `CFF Art. 69` (DOF `09-04-2026`)
   - `"lfpiorpi:18"` → `LFPIORPI Art. 18 fracc. I y VII` (DOF `16-07-2025`)
   - `"lfpiorpi:38"` → `LFPIORPI Art. 38` (DOF `16-07-2025`)
4. **Listas de bloqueo exacto (`_BLOCK_LISTS`)**: `SAT_69B`, `SAT_49_BIS`, `OFAC_SLS`, `ONU_UNSC`, `PDN_S3P`, `PDN_S3S`, `WORLD_BANK`. Una coincidencia `rfc_exact` o `name_exact` contra estas listas emite `code = "SCREEN_BLOCK_HIT"` y `sev = "BLOCK"`.
5. **Listas y coincidencias de revisión (`WARN`)**: `SAT_69B_BIS`, `SAT_69` (y variantes como `SAT_69_NO_LOCALIZADO`), cualquier coincidencia aproximada `name_fuzzy` o jurisdicción de riesgo `GAFI_REFIPRE` emiten `code = "SCREEN_REVIEW_HIT"` y `sev = "WARN"`.
6. **Campos opcionales en `entries[]`**: `rfc` puede ir vacío (`""`) en listas internacionales (`OFAC_SLS`, `ONU_UNSC`, `WORLD_BANK`, `PDN_S3S`). Si la fuente tiene `publicacion_id` de Glosador DOF, puede incluirse como campo adicional (`"dof_pub_id"`) sin romper la compatibilidad de `lex_core.screening`.

---

## 4. Reutilización del motor compartido (`lex_core.screening`)

Para garantizar paridad exacta entre el CLI local, la WebApp y el MCP, **no reimplementar** la normalización ni el algoritmo de similitud en otro lenguaje o módulo paralelo: importar y usar directamente `lex_core.screening` (o empaquetar `lex_core` como dependencia interna compartida).

### Funciones y modelos clave en `src/lex_core/screening.py` y `src/lex_core/models.py`

- **`normalize_rfc(rfc: str) -> str`**: convierte a mayúsculas y conserva únicamente `[A-Z0-9]`.
- **`normalize_name(text: str) -> str`**: elimina acentos (`NFD` → ASCII), signos de puntuación y tokens de ruido (`_NOISE_TOKENS`: `sa`, `de`, `cv`, `sapi`, `srl`, `sc`, `ac`, `sab`, `ltd`, `llc`, `inc`, `corp`, `lic`, `ing`, `dr`, `don`, `dona`, `baron`, `condesa`, `lord`, `archiduque`, `excelentisimo`, `sr`, `sra`, `el`, `la`, `los`, `las`, `del`, `y`).
- **`name_similarity(a: str, b: str) -> float`**: similitud híbrida (`0.0` a `1.0`) calculada como el máximo entre `SequenceMatcher` directo, `SequenceMatcher` sobre tokens ordenados (`len > 1`) y `0.9 * overlap` de conjuntos de tokens cuando `min(len(set_a), len(set_b)) >= 2`.
- **`screen_target(target: ScreenTarget, watchlists: dict, rp: Rulepack, *, threshold: float = 0.78, fecha: date | None = None) -> Dictamen`**:
  - Evalúa titular, `aliases[]` y `entidades_vinculadas[]` (cada uno con su `rol`).
  - Prioriza `rfc_exact` (`score = 1.0`).
  - Clasifica nombres: `>= 0.999` → `name_exact`; `>= threshold` (`0.78` por defecto) → `name_fuzzy`.
  - Cruza códigos ISO de `jurisdicciones` y vinculados contra `jurisdicciones_riesgo` → `lista = "GAFI_REFIPRE"`, `match_type = "jurisdiction"`.
  - Devuelve `Dictamen` con `ok`, `code` (`ALLOWED`, `SCREEN_REVIEW_HIT`, `SCREEN_BLOCK_HIT`), `sev` (`INFO`, `WARN`, `BLOCK`), `fund[]`, `act[]`, `rp`, **`hso: true`**, `disclaimer` y `calc.matches[]` (`WatchlistMatch`).

### Requisitos obligatorios en WebApp y MCP (`listas_verificar`)

1. **Cero retención de PII en consultas**: los nombres, RFCs, aliases o lotes consultados en WebApp ("Verificador de Listas y KYC") y en `listas_verificar` **no se guardan** en base de datos, logs de aplicación, analítica ni caché persistente. Sólo pueden registrarse métricas agregadas anónimas (p. ej. conteo de consultas o latencia).
2. **Vínculo directo al oficio del DOF**: cada `WatchlistMatch` debe mostrar `oficio_dof` (y `fecha_dof`) y, cuando corresponda a publicaciones mexicanas (`SAT_69B`, `SAT_49_BIS`, `SAT_69B_BIS`, `SAT_69`), enlazar directamente al documento/publicación del DOF dentro de Glosador para cotejo inmediato por el abogado.
3. **Revisión humana (`hso: true`) y Semáforo Opaco (`Art. 38 LFPIORPI`)**: toda respuesta incluye `hso: true`, advertencia legal (`disclaimer`) y la recomendación explícita de validar homonimias en coincidencias `name_fuzzy` (CURP, pasaporte o fecha de nacimiento) antes de rechazar o emitir aviso. En coincidencias con `OFAC_SLS`, `PDN_S3S` o `PDN_S3P`, se agrega el fundamento `lfpiorpi:38` (reserva de información).

---

## 5. Restricciones innegociables

1. **Terminología en español en UI y herramientas**: tanto la interfaz en Glosador WebApp ("Verificador de Listas y KYC", etiquetas como *Presunto*, *Definitivo*, *Desvirtuado*, *Coincidencia exacta*, *Coincidencia aproximada*, *Revisión humana requerida*) como la herramienta MCP (`listas_verificar` y sus parámetros/descripciones) deben estar redactadas en español jurídico claro.
2. **UIF Lista de Personas Bloqueadas (LPB) únicamente en local**: la LPB es información reservada (`Art. 38 LFPIORPI`) sin API pública; cada sujeto obligado la importa de forma local desde su buzón SPPLD y la cruza con `glosador-cli` en su propia infraestructura. **Nunca** subir, almacenar ni consultar la LPB en `glosador-listas`, Glosador WebApp ni Glosador MCP.
3. **Sin scrapers externos en el core de Glosador**: el repositorio y servicios centrales de Glosador (DOF, leyes federales, códigos, gacetas estatales) no deben importar ni ejecutar scrapers de SAT CSVs, OFAC, ONU, PDN ni Banco Mundial. Todo consumo hacia la nube ocurre únicamente consumiendo el artefacto firmado `glosador.watchlist_snapshot.v1` publicado por `glosador-listas`.
