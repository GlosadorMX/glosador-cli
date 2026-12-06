# Mapa Visual: `glosador` CLI, Paquetes Verticales y Paquetes de Reglas Autocontenidos

> **Propósito**: distinguir el **CLI base generalista (`glosador`)** del **paquete vertical especialista (`compliance`)**, explicar cómo un paquete de reglas (*Rulepack*) autocontenido elimina llamadas innecesarias a `ley leer` en tiempo de ejecución mediante carpetas locales con los artículos congelados de la materia (`corpus/`), y detallar los 7 canarios interpretativos, el ecosistema de listas SAT/OFAC/PDN y los 10 clientes sintéticos.

---

## 1. Arquitectura en Dos Capas: CLI Base Generalista vs. Paquete Vertical Especialista

El paquete de cumplimiento **no debe depender de `ley leer` en tiempo de ejecución** para verificar umbrales de UMAs ni fundamentos conocidos de su materia. Un paquete vertical especializado **empaqueta sus propios IDs y textos congelados en carpetas dentro del paquete de reglas** (compilados al empaquetar desde Glosador), dejando a `ley buscar` / `ley leer` / `dof consultar` como **consulta abierta (fuera de materia)** del CLI base.

```mermaid
flowchart LR
    U["Usuario o Agente IA"] --> CLI["glosador (CLI Base: schema, formato json-min, --fields, --out, codigos de salida)"]

    subgraph BASE["Capa 1: CLI Base Generalista (Nube / Empaquetado / Consulta abierta)"]
        direction TB
        B1["glosador schema [cmd] (descubrimiento progresivo)"]
        B2["glosador sync (compila/descarga paquetes firmados + deltas de listas)"]
        B3["Consulta abierta (fuera de materia): ley buscar | ley leer | dof consultar"]
    end

    subgraph VERT["Capa 2: Paquete Vertical Especialista (glosador-compliance-inmobiliario - 100% Local)"]
        direction TB
        V1["compliance check-tx | check-fiscal (vivos hoy, 0 red, 0 httpx)"]
        V2["compliance cite <doc:art> (lee corpus/ congelado en <5 ms, 0 red)"]
        V3["compliance check-screen | check-bc | [Fase 2/3] check-nom247 | xml build"]
        RP["Paquete Autocontenido: params + reglas + corpus/ (IDs congelados) + watchlists/"]
        V1 --- RP
        V2 --- RP
        V3 --- RP
    end

    CLI --> BASE
    CLI --> VERT
    B2 -.->|"Al empaquetar/sincronizar verifica SHA-256 contra Glosador MCP"| RP
```

### Hoja rápida de comandos: qué pertenece al vertical y qué es consulta abierta

| Comando | Capa | Red / PII | Cuándo usarlo |
| :--- | :--- | :--- | :--- |
| `glosador schema [cmd]` | CLI Base | Local / 0 PII | Antes de adivinar banderas o estructura JSON |
| `glosador compliance check-tx --input op.json` | Vertical Inmobiliario | **100 % Local / 0 PII** | Umbral `8,025 UMA`, ventana `6M`, efectivo `Art. 32` |
| `glosador compliance check-fiscal --input op.json` | Vertical Inmobiliario | **100 % Local / 0 PII** | Prorrateo IVA (`habitacional` vs. `comercial`) y LISR efectivo |
| `glosador compliance cite <doc:art>` | Vertical Inmobiliario | **100 % Local / 0 PII** | Leer el texto exacto del artículo **congelado en `corpus/`** (`< 5 ms`) |
| `glosador compliance check-screen --input op.json` | Vertical Inmobiliario | **100 % Local / 0 PII** | Cruce local exacto y aproximado contra listas SAT, OFAC, PDN y Banco Mundial |
| `glosador compliance check-bc --input grafo.json` | Vertical Inmobiliario | **100 % Local / 0 PII** | Resolución de Beneficiario Controlador (`>15%` CFF vs. `25%` LFPIORPI) |
| `glosador ley buscar <query>` | Base (Consulta abierta) | Nube / texto público | Solo al investigar normas fuera del vertical inmobiliario |
| `glosador ley leer <doc_id> --art <art>` | Base (Consulta abierta) | Nube / texto público | Solo al compilar el paquete o consultar fuera de `corpus/` |
| `glosador dof consultar [query]` | Base (Consulta abierta) | Nube / texto público | Publicaciones puntuales del DOF fuera del índice local |

---

## 2. Cómo auditar la respuesta de un Agente de Cumplimiento en 4 pasos (0 llamadas de red)

Un auditor verifica el dictamen **100 % sin conexión** contra el mismo paquete autocontenido de la fecha de operación (*tempus regit actum*). `ley leer` en vivo es opcional y solo sirve para consultar normas externas o verificar reformas posteriores:

```mermaid
sequenceDiagram
    participant Auditor as "Abogado / Auditor"
    participant Agente as "Agente IA"
    participant CLI as "compliance (Local lex_core)"
    participant Corpus as "corpus/ del Paquete (Congelado)"
    participant MCP as "glosador ley leer (Consulta abierta)"

    Agente->>CLI: "glosador compliance check-tx --input op.json"
    CLI-->>Agente: "{ok:false, code:PLD_ACUMULACION_6M, sev:WARN, fund:[...], rp:2026.12.01, hso:true}"
    Agente-->>Auditor: "Presenta dictamen citando fund y hso:true"

    Note over Auditor,CLI: "Paso 1 y 2: Reproducibilidad determinista local (0% IA, 0 red)"
    Auditor->>CLI: "glosador compliance check-tx --input op.json --format json"
    CLI-->>Auditor: "Mismo calc{} y mismo rp=2026.12.01"

    Note over Auditor,Corpus: "Paso 3: Cotejo instantaneo contra corpus/ congelado del paquete"
    Auditor->>Corpus: "glosador compliance cite lfpiorpi:17_V --rulepack 2026.12.01"
    Corpus-->>Auditor: "Redaccion exacta vigente al dia del acto + sha256"

    opt Excepcion: norma fuera del paquete o auditoria de reformas posteriores
        Auditor->>MCP: "glosador ley leer <otro_doc> --art <art>"
        MCP-->>Auditor: "Texto vivo en Glosador MCP"
    end

    Note over Auditor: "Paso 4: Revisar forks[] interpretativos y firmar decision humana (hso:true)"
```

---

## 3. Anatomía de un Paquete de Reglas Autocontenido y Flujo de Positivo

Guardar carpetas dedicadas de artículos (`corpus/`) dentro del propio paquete resuelve dos problemas críticos:
1. **Eficiencia en ejecución (`< 5 ms`, 0 tokens de red)**: el vertical no consulta `ley_leer` para confirmar `8,025 UMA` ni citar `Art. 17 V` o `Art. 32 I`. Al compilar el paquete ya se validaron los `sha256` contra Glosador.
2. **Auditoría histórica a 10 años (`Art. 18 IV LFPIORPI`)**: si en 2029 un auditor revisa una operación de diciembre de 2026, `ley leer` en vivo devolvería la ley ya reformada en 2028; en cambio `corpus/` dentro del paquete `2026.12.01` congela la redacción exacta vigente al día del acto.

```text
rulepacks/inmobiliario-mx/2026.12.01/
├── manifest.json            # Vigencia [2026-12-01, 2027-02-01), SHA-256 por archivo, firma Ed25519
├── params.json              # UMA 2026 (117.31), umbrales (8,025 UMA), tasas IVA/LISR
├── rules/                   # Reglas deterministas + bifurcaciones interpretativas (C-01..C-07)
├── corpus/                  # Carpetas dedicadas por instrumento (IDs y textos congelados)
│   ├── lfpiorpi/            # 3.json, 17_V.json, 18.json, 32.json, 38.json
│   ├── rcg_115_2026/        # Articulos RCG congelados (p. ej. dof/gYRqloDzM8TRLYf-GdQ.json)
│   ├── cff/                 # 32-B_Quater.json, 49_Bis.json, 69.json, 69-B.json, 69-B_Bis.json
│   ├── liva/ & lisr/        # 9_II.json, 27_III.json, 76_XV.json
│   └── dof/                 # gJ2kbEkqt5vBvmBiebg.json (UMA 2026), gYRqloDzM8TRLYf-GdQ.json
└── watchlists/              # Indices locales (SAT, OFAC, ONU, PDN S3S/S3P, Banco Mundial, GAFI)
```

```mermaid
flowchart TD
    RP["Paquete Autocontenido (inmobiliario-mx/2026.12.01/)"] --> B1["1. manifest.json (vigencia bitemporal + SHA-256 + Ed25519)"]
    RP --> B2["2. params.json (UMA, topes, tasas)"]
    RP --> B3["3. rules/ (reglas deterministas + bifurcaciones interpretativas)"]
    RP --> B4["4. corpus/ (carpetas con IDs y articulos congelados)"]
    RP --> B5["5. watchlists/ (indices locales SAT, OFAC, PDN, ONU)"]

    IN["Entrada JSON (op.json / cliente CRM)"] --> V{"Vigencia valida para fecha?"}
    V -->|"No"| E4["Salida 4: RULEPACK_STALE (no inventa reglas)"]
    V -->|"Si"| EVAL["Motor lex_core evalua reglas y listas en local"]

    EVAL -->|"Sin hallazgos"| E0["Salida 0: ok=true, sev=INFO, code=ALLOWED"]
    EVAL -->|"Positivo (WARN o BLOCK)"| E2["Salida 2: ok=false, fund[], calc{}, forks[], hso=true"]

    E2 --> SPLIT{"Patron Semaforo Opaco (Art. 38 LFPIORPI)"}
    SPLIT -->|"Vista comercial / CRM"| PUB["Puerta publica: semaforo + requisito generico (sin alertar al cliente)"]
    SPLIT -->|"Oficial de Cumplimiento"| PRIV["Canal reservado: detalle PEP, listas, reloj 24h y forks[]"]
```

### Cómo modelar interpretaciones humanas en Rulepack v2 (`postura` + `forks[]`)

En cumplimiento antilavado y fiscal hay reglas exactas (`8,025 UMA`) y zonas donde una DACG o RCG admite más de una lectura razonable. En lugar de esconder esa decisión dentro de un `if`, **Rulepack v2** la vuelve explícita y configurable por cliente:

```json
{
  "rule_id": "BC_EMPATE_25_PCT",
  "policy_stance": "conservadora",
  "eval_conservadora": "max_pct_grupo >= 25.0 or max_pct_individual > 15.0",
  "eval_literal": "max_pct_individual > 25.0",
  "sev": "WARN",
  "fund": [
    {"doc": "lfpiorpi", "art": "3 fracc. III inc. b subinc. ii", "dof": "16-07-2025", "corpus_ref": "lfpiorpi:3"},
    {"doc": "cff", "art": "32-B Quater fracc. II inc. b", "dof": "09-04-2026", "corpus_ref": "cff:32-B_Quater"}
  ],
  "interpretive_forks": [
    {
      "fork_id": "C-01",
      "duda": "Cuatro socios con 25.00% exacto o vinculo familiar: aplica control en grupo o umbral CFF > 15%?",
      "postura_conservadora": "Recabar identificacion de los 4 como Beneficiario Controlador por grupo/control efectivo o umbral fiscal CFF > 15%.",
      "postura_literal": "Ninguno supera > 25% individual en LFPIORPI; escalar a criterio de control por asamblea/administracion (subinc. i y iii)."
    }
  ]
}
```

Así, cuando el paquete de reglas da positivo en una zona gris, **el dictamen devuelve `forks[]`** mostrando al abogado qué postura disparó la alerta y cuál es la lectura alternativa documentada, con `corpus_ref` directo a la carpeta local del paquete.

---

## 4. Matriz de 7 Canarios Interpretativos de DACGs / RCG (Actividades Vulnerables)

Todos los fundamentos citados están verificados contra el corpus vivo de Glosador (`LFPIORPI` reforma DOF `16-07-2025`, `Acuerdo 115/2026 RCG` DOF `07-08-2026`, `CFF` reforma DOF `09-04-2026`, `LIVA` y `LISR`):

| Canario | Tema / Zona gris | Lectura Literal | Lectura Conservadora (Por defecto) | Fundamento verificado |
| :--- | :--- | :--- | :--- | :--- |
| **C-01** | **Empate `25.00%` y cadenas societarias de BC** | Solo es BC quien supere `> 25%` individual del capital social | Suma participación de grupo/familiares, revisa control por asamblea/administración y cruza umbral fiscal `> 15%` | `LFPIORPI Art. 3 fracc. III inc. b` (`16-07-2025`); `RCG Art. 3 fracc. IV` (`07-08-2026`); `CFF Art. 32-B Quáter` (`09-04-2026`) |
| **C-02** | **Preventa vs. Recepción de recursos y A. en P.** | Trata todo apartado como compraventa (`fracc. V`) hasta escritura | Si fondea obra o usa Asociación en Participación, clasifica en `fracc. V Bis` y obliga al **asociante** a registrarse | `LFPIORPI Art. 17 fraccs. V y V Bis` (`16-07-2025`); `RCG Art. 10 Sexies 1` (`07-08-2026`) |
| **C-03** | **Acumulación 6M entre terceros o copropietarios** | Acumula únicamente operaciones del mismo RFC/persona jurídica | Acumula operaciones vinculadas al mismo Beneficiario Controlador, cónyuge o mismo inmueble | `LFPIORPI Art. 17 penúltimo párrafo` (`16-07-2025`) |
| **C-04** | **Efectivo en ventanilla, pago por tercero y cripto** | Solo bloquea efectivo directo del comprador en ventanilla de la desarrolladora | Bloquea efectivo depositado en banco (`Art. 32` expreso), exige origen de tercero pagador y cruza `USDC`/billeteras (`fracc. XVI`) | `LFPIORPI Art. 32 primer párr. y fracc. I`, `Art. 17 fracc. XVI` (`16-07-2025`) |
| **C-05** | **Enfoque Basado en Riesgos, ex-PEPs y Reloj de 24 horas** | Solo marca PEP vigente en cargo público federal | Extiende monitoreo EBR a ex-PEPs recientes, familiares directos sin perfil fiscal y dispara alerta interna `24h` opaca | `LFPIORPI Art. 18 fracc. VII`, `Art. 38` (`16-07-2025`); `RCG Art. 10 Septies` (`07-08-2026`) |
| **C-06** | **Fideicomiso Zona Restringida y estructura extranjera multi-salto** | Identifica únicamente al fideicomisario inmediato | Sube hasta persona física última en fideicomitente, fiduciario, fideicomisario y quien ejerza control contingente | `RCG Art. 10 Sexies` (`07-08-2026`); `CFF Art. 32-B Quáter` (`09-04-2026`) |
| **C-07** | **Condo-Hotel / Fondo de Rentas (IVA exento vs. 16%)** | Si la escritura dice "casa habitación", aplica exención `Art. 9 II` | Si hay contrato obligatorio de operación hotelera/fondo de rentas, grava `16%` por exclusión expresa de hoteles | `LIVA Art. 9 fracc. II` (`12-11-2021`); `LISR Art. 27 III`, `76 XV` (`01-04-2024`) |

---

## 5. Ecosistema de Listas SAT + Sanciones + Anticorrupción (Motor Compartido y Proyecto Railway Dedicado)

**No es una disyuntiva entre CLI, WebApp y MCP**: los tres consumen el **mismo motor `lex_core.screening`** (cruce exacto por RFC/nombre + **coincidencia aproximada de nombres** para detectar homonimias y variaciones tipográficas). Además, para no acoplar la ingesta del DOF y gacetas estatales con fuentes externas heterogéneas (OFAC, ONU, PDN, Banco Mundial, CSVs del SAT), la recolección vive en un **proyecto separado en Railway (`glosador-listas`)** con sus propias tareas programadas (*crons*).

```mermaid
flowchart LR
    subgraph RAIL_EXT["Proyecto Railway Dedicado: glosador-listas (Fuentes Externas al DOF y Gacetas)"]
        direction TB
        CR1["cron_sat_listas (69-B, 49 Bis, 69-B Bis, 69)"]
        CR2["cron_ofac_sls (US Treasury SLS XML + Deltas)"]
        CR3["cron_unsc_xml (ONU Consejo de Seguridad)"]
        CR4["cron_pdn_s3 (SESNA S3S/S3P + SFP)"]
        CR5["cron_bm_gafi (Banco Mundial + GAFI/REFIPRE)"]
        SNAP["Cortes Inmutables Versionados (SHA-256 + indice normalizado)"]
        CR1 --> SNAP
        CR2 --> SNAP
        CR3 --> SNAP
        CR4 --> SNAP
        CR5 --> SNAP
    end

    ENGINE["Motor Compartido lex_core.screening (RFC exacto + Coincidencia aproximada + Riesgo pais)"]
    SNAP --> ENGINE

    ENGINE -->|"glosador compliance check-screen (lote CRM local, 0 PII)"| P1["CLI Local (vivos check-screen + cite)"]
    ENGINE -->|"Buscador de cumplimiento puntual o lote efimero"| P2["Glosador WebApp (Verificador de Listas y KYC + enlace al DOF)"]
    ENGINE -->|"listas_verificar (exacto + aproximado para agentes web)"| P3["Glosador MCP"]
```

### Cómo conviven las 3 puertas sobre el mismo motor de cruce

- **CLI (`glosador compliance check-screen`)**: evalúa prospectos individuales o un CRM completo en local (`< 50 ms`, **0 PII a la nube**), reportando coincidencias exactas y aproximadas (umbral configurable).
- **Glosador WebApp ("Verificador de Listas y KYC")**: ofrece al abogado una interfaz visual eficiente para cruzar factureros SAT (`69-B`, `49 Bis`, `69-B Bis`, `69`) y sancionados con detección de nombres parecidos, enlazando al oficio oficial del DOF sin guardar datos personales del cliente.
- **Glosador MCP (`listas_verificar`)**: expone el mismo cruce exacto y aproximado para agentes sin terminal.
- **Aislamiento en Railway**: `glosador-listas` corre sus propios *crons* y publica cortes firmados; el núcleo de Glosador (DOF/leyes/gacetas estatales) nunca se bloquea ni contamina por fallos de fuentes o APIs externas.

### Subtabla A — Las 4 Listas Oficiales del SAT (`CFF` corte 09-04-2026)

| Lista SAT | Fundamento | Qué detecta y por qué importa en inmobiliario | Fuente pública |
| :--- | :--- | :--- | :--- |
| **EFOS (`Art. 69-B`)** | `CFF Art. 69-B` | Contribuyentes que facturan operaciones simuladas (*Presuntos*, *Definitivos*, *Desvirtuados*, *Sentencia Favorable*). Evita que el desarrollador o comprador se convierta en **EDO** (quien deduce CFDIs falsos). | CSV oficial SAT + oficios DOF en Glosador |
| **CFDIs Falsos (`Art. 49 Bis`, ¡reforma 2026!)** | `CFF Art. 49 Bis fracc. X` | Visitas domiciliarias con suspensión inmediata de facturación por presunción de CFDIs falsos; el SAT ya publica oficios nominales en el DOF (`Oficio 500-05-...`). **Alto valor diferenciador 2026**. | DOF en Glosador + Portal SAT |
| **Transmisión indebida de pérdidas (`Art. 69-B Bis`)** | `CFF Art. 69-B Bis` | Reestructuras, escisiones o cambios de accionistas para aprovechar pérdidas fiscales indebidas. Crítico al adquirir o asociarse con `S.A.P.I.` o vehículos de proyecto. | DOF / Portal SAT |
| **Lista negra general (`Art. 69`)** | `CFF Art. 69` duodécimo párrafo | Contribuyentes **No Localizados**, con **créditos firmes/exigibles**, cancelados, condonados o con sentencia firme por delito fiscal. | CSVs abiertos del SAT |

### Subtabla B — Listas Internacionales y Anticorrupción clasificadas por retorno (ROI)

| Prioridad / Retorno | Lista / API | Formato y costo | Qué resuelve en cumplimiento |
| :--- | :--- | :--- | :--- |
| **Retorno #1 Internacional** | **OFAC SDN y Sanciones Consolidadas (Servicio SLS del Tesoro de EE. UU.)** | **Gratis y oficial** (`https://sanctionslist.ofac.treas.gov/`): `SDN_ENHANCED.XML`, `CONSOLIDATED.XML`, CSV y **deltas** vía `GET`. | Bloqueo de sancionados por EE. UU.; indispensable en zonas turísticas, dólares y compradores extranjeros. |
| **Retorno #1 Anticorrupción MX** | **PDN México (`S3S` y `S3P` de SESNA) + SFP** | **Gratis y oficial**: API OpenAPI y datos abiertos JSON/CSV. | Servidores públicos (`S3S`) y particulares/constructoras (`S3P`) sancionados por faltas graves o corrupción. |
| **Retorno #2 Internacional** | **ONU Consejo de Seguridad (Lista Consolidada)** | **Gratis y oficial**: XML consolidado. | Obligación vinculante en México de bloqueo/congelamiento inmediato. |
| **Retorno #3 Obra / Socios** | **Banco Mundial — Empresas Inhabilitadas (+ BID/BAD/BERD)** | **Gratis y oficial**: descarga pública estructurada. | Proveedores y constructoras inhabilitadas por fraude o colusión internacional. |
| **Retorno #4 Riesgo País** | **GAFI/FATF (Lista Negra y Gris) + REFIPRE (`LISR`)** | **Gratis**: tabla compacta (< 40 jurisdicciones). | Motor de Enfoque Basado en Riesgos (`RCG Art. 10 Septies`) para sociedades de Panamá, BVI, Chipre, etc. |
| **Retorno #5 PEPs (Evaluar licencia)** | **OpenSanctions (`sanctions` + `peps`)** | JSON `FollowTheMoney` + API `/match`. Gratis `CC BY-NC` (desarrollo/investigación); **licencia comercial** en producción. | Cobertura unificada de PEPs globales/mexicanos para MVP; en producción requiere licencia o fuente oficial propia. |
| **Archivo Propio Local (Obligatorio)** | **UIF Lista de Personas Bloqueadas (LPB)** | **Sin API pública** (`Art. 38 LFPIORPI`, reservada). | El sujeto obligado importa su archivo LPB cifrado desde el buzón SPPLD y `glosador` lo cruza 100 % en local. |

---

## 6. Catálogo de los 10 Clientes Sintéticos Difíciles (`examples/crm_clientes_dificiles.json`)

> **Aviso**: todos los nombres, RFCs, estructuras societarias y banderas de listas son **100 % ficticios** para pruebas de ingeniería y auditoría.

| ID | Prospecto ficticio | Trampa jurídica / técnica | Canario | Dictamen Fase 1 (`lex_core`) | Señal Fase 2 (Listas / BC / EBR) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `CLI-01` | **Barón Maximiliano de la Torre y Valdepeñas** | Suma exacta al centavo en 6M (`$941,412.75` = `8,025.00 UMA`) excluyendo pago de hace 6M + 1 día | `C-03` | `PLD_ACUMULACION_6M` (salida `2`) | Ventana móvil estricta |
| `CLI-02` | **Condesa Anastacia von Eschenbach-Mendoza (Fideicomiso Estrella Polar 404)** | Fideicomiso zona restringida + BVI + Delaware LLC + 4 socios al `25.00%` exacto | `C-01`, `C-06` | `PLD_AVISO_REQUERIDO` (salida `2`) | Empate `25%` PLD vs `>15%` CFF + grafo BC |
| `CLI-03` | **Don Serafín "El Rey del Mármol" Alcántara Montemayor** | `$960,000 MXN` en efectivo depositado en ventanilla + pago por cuñado | `C-04` | `PLD_EFECTIVO_PROHIBIDO` (`BLOCK`, salida `2`) | Origen tercero + prohibición `Art. 32` |
| `CLI-04` | **Consorcio Inmobiliario Fénix del Caribe, S.A.P.I. de C.V. (A. en P.)** | A. en P. de 45 días (`Art. 17 V Bis`) + asociado en lista `SAT 69-B` definitivo | `C-02` | `PLD_AVISO_REQUERIDO` (`17 V Bis`, salida `2`) | `SAT 69-B` definitivo + `69-B Bis` |
| `CLI-05` | **Excelentísimo Lic. Juvenal Aristóteles Mondragón-Zavala** | Ex-PEP estatal comprando `$18M MXN` vía hija de 22 años sin ingresos + `PDN S3S` | `C-05` | `PLD_AVISO_REQUERIDO` (salida `2`) | PEP + `PDN S3S` + reloj 24h + Semáforo Opaco |
| `CLI-06` | **Valkiria Obsidian Investments, S.A. (Panamá) & Helios Cyprus Ltd.** | Cadena Panamá-Chipre + director nominativo con coincidencia aproximada OFAC | `C-06` | `PLD_AVISO_REQUERIDO` (salida `2`) | `OFAC` aproximado + `GAFI/REFIPRE` alto riesgo |
| `CLI-07` | **Doña Esmeralda "La Emperatriz de la Hotelería" Quintanilla del Valle** | Condo-hotel con fondo de rentas + apartado `$120,000 MXN` en efectivo | `C-07` | PLD `ALLOWED` (`0`) / Fiscal `FISCAL_INFORMATIVA_100K` (`2`) | Prorrateo IVA `LIVA Art. 9 II` (hotel vs. casa) |
| `CLI-08` | **Lord Iñaki Satoshi Altamirano / Soberana Digital Cripto-Bienes** | Copropiedad `50/50` + fondeo `USDC` en billetera propia + `SAT Art. 69` no localizado | `C-04` | `PLD_AVISO_REQUERIDO` (salida `2`) | Activos virtuales `Art. 17 XVI` + `SAT Art. 69` |
| `CLI-09` | **Constructora y Pavimentos del Altiplano Dorado, S.A. de C.V.** | Transferencia `$800,000 MXN` (< umbral `8,025 UMA`), pero sancionada en 3 listas | `C-05` | `ALLOWED` (`0`) — **punto ciego sin listas** | **`SAT 49 Bis` (CFDI falso) + `PDN S3P` + Banco Mundial** |
| `CLI-10` | **Archiduque Teófilo Octavio de Bourbon-Puebla** | **Control negativo**: nombre complejo + doble nacionalidad, operación limpia | `C-03` | `ALLOWED` (`0`) en `check-tx` y `check-fiscal` | Sin alertas (valida tasa de falsos positivos) |
