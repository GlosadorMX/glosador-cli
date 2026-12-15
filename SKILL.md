---
name: glosador-cli
description: Glosador CLI (v0.3.0, Apache-2.0) — consulta legislacion mexicana, KYC CFF/internacional, Sidecar cero-PII y verificador PQC ML-DSA-65 + Merkle SHA-384.
---

# Glosador CLI (`glosador` `0.3.0`)

1. **Descubre y diagnostica antes de adivinar**:
   - `glosador doctor` → diagnostico 100% offline de CLI, Python, perfil activo, Rulepack (`SHA-256` y vigencia), watchlists y API key (sin imprimir secretos).
   - `glosador --version` (`-V`) → imprime JSON compacto con `version` (`0.3.0`) y `rulepack` activo.
   - `glosador verify-cert <cert.json> --roots <glosador-keys.json>` → verificacion 100% offline PQC (`Ed25519 + ML-DSA-65` FIPS 204) y Merkle `SHA-384`.
   - `glosador schema` o `glosador schema <cmd>` → lista comandos y esquemas antes de armar un JSON o flags.
   - `glosador profile init|list|show|use` (y `--profile <nombre>` o `GLOSADOR_HOME`) → aisla postura, formato y `watchlists/latest.json` por despacho sin guardar secretos en disco.

2. **Ahorro de contexto y formato**:
   - Fuera de TTY sale `json-min` en una linea (para humanos `--format text` imprime texto limpio).
   - Usa `--fields k1,k2`, `--limit N` (listas/clientes), `--out archivo.json` (recibo en stdout) e `--input -` (`stdin`).
   - `glosador install-skill [--target agents|claude|codex|cursor]` copia esta skill a la carpeta local del agente.

3. **Vertical `compliance` (100% local, 0 red, 0 PII a la nube)**:
   - `glosador compliance cite [ref | --list]` → texto congelado de `corpus/` del Rulepack (sin llamar a la nube).
   - `glosador compliance rulepack-verify [--fecha YYYY-MM-DD]` → vigencia bitemporal y `SHA-256` de `corpus/`.
   - `glosador compliance check-tx --input examples/tx_apartado.json` → umbral 8,025 UMA, acumulacion 6M y tope efectivo LFPIORPI.
   - `glosador compliance check-fiscal --input examples/tx_fiscal_mixto.json` → prorrateo IVA (`--stance conservadora|literal`, condo-hotel C-07) y efectivo LISR.
   - `glosador compliance check-screen --input examples/crm_clientes_dificiles.json` → cruce local SAT (`69-B`, `49 Bis`, `69`), OFAC, ONU, PDN y Banco Mundial.
   - `glosador compliance check-bc --input examples/bc_cli02.json [--stance conservadora|literal]` → Beneficiario Controlador (`> 15%` CFF vs `> 25%` LFPIORPI) y `forks[]`.
   - `glosador compliance check-crm --input examples/crm_clientes_dificiles.json [--stance conservadora|literal]` → auditoria unificada PLD + Fiscal + Listas con Semaforo Opaco.
   - `glosador compliance check-nom247 --input examples/nom247_apartado.json` → NOM-247-SE-2021 / LFPC y sello `evidence_sha256`.
   - `glosador compliance check-privacidad --input examples/privacidad_kyc.json` → LFPDPPP / RLFPDPPP (aviso, consentimiento expreso y ARCO).

4. **Autenticacion, sincronizacion y herramientas Glosador MCP**:
   - Auth: `glosador auth login [--write]` (OAuth 2.1 PKCE S256 `glosador-cli`), `glosador auth status`, `glosador auth logout` — o `GLOSADOR_API_KEY` en entorno/`.env` para headless.
   - Sincronizacion autenticada: `glosador sync lists`, `glosador sync params`, `glosador sync rulepack <slug>`.
   - KYC en vivo (`revision_kyc`): `glosador kyc revisar "<nombre>" --rfc <RFC>` (o `glosador listas verificar`).
   - Leyes: `ley buscar "<query>"`, `ley estructura <doc_id>`, `ley leer <doc_id> --art <num>`, `ley leer-batch <doc:art>...`.
   - DOF: `dof consultar "<query>"`, `dof consultar-batch --input <json|->`.
   - SJF: `juris consultar "<query>" | --registro <num> | --doc <id> --art <num>`.
   - Cuenta, alertas y feedback (`mcp.write` en `gestionar`): `biblioteca consultar|gestionar`, `radar consultar|gestionar`, `cuenta planes`, `feedback enviar <missing_result|stale_law|sugerencia|...> --comment "..."`.
   - Usa `--raw` si necesitas el envelope MCP completo sin poda.

5. **Exit codes**:
   - `0` limpio · `2` alerta (`WARN`) o bloqueo (`BLOCK`, revisa `sev`) · `3` entrada invalida · `4` Rulepack vencido · `5` auth/plan · `6` fuente no verificable.

6. **Reglas juridicas**:
   - Cita siempre `fund` (`doc`, `art`, `dof`); jamas inventes articulos.
   - Nunca presentes `compliance` como asesoria legal ni reemplaces al sujeto obligado (`e.firma`).
   - Si `hso: true`, requiere revision y firma humana responsable.
