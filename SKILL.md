---
name: glosador-cli
description: CLI compacto para consultar legislacion mexicana vigente y evaluar compliance inmobiliario local sin PII.
---

# Glosador CLI (`glosador`)

1. **Descubre antes de adivinar**: corre `glosador schema` para listar comandos o `glosador schema <cmd>` antes de armar un JSON o flags.
2. **Ahorro de contexto**: fuera de TTY sale `json-min` en una linea. Usa `--fields k1,k2`, `--limit N` (en listas de resultados/clientes) o `--out archivo.json` (guarda completo y deja recibo en stdout). `--input -` lee desde `stdin`.
3. **Vertical `compliance` (100% local, 0 red, 0 PII a la nube)**:
   - `glosador compliance cite [ref | --list]` → texto congelado de `corpus/` del Rulepack (sin llamar a la nube).
   - `glosador compliance check-tx --input op.json` → umbral 8,025 UMA, acumulacion 6M y tope efectivo LFPIORPI.
   - `glosador compliance check-fiscal --input op.json` → prorrateo IVA (`--stance conservadora|literal`, condo-hotel C-07) y efectivo LISR.
   - `glosador compliance check-screen --input op_o_crm.json` → cruce local SAT (`69-B`, `49 Bis`, `69`), OFAC, PDN y Banco Mundial (exacto + aproximado).
   - `glosador compliance check-bc --input grafo.json [--stance conservadora|literal]` → Beneficiario Controlador (`>15%` CFF vs `25%` LFPIORPI) y `forks[]`.
   - `glosador compliance check-crm --input crm.json [--stance conservadora|literal]` → auditoria unificada PLD + Fiscal + Listas con Semaforo Opaco.
4. **Sincronizacion y consulta abierta**:
   - `glosador sync lists --source <ruta_o_url> [--sha256 H]` → guarda corte local de listas validando integridad.
   - Escape hatch (`GLOSADOR_API_KEY` en entorno o `.env`): `glosador ley buscar "<query>"`, `glosador ley leer <doc_id> --art <num>`, `glosador dof consultar "<query>"`.
5. **Exit codes**: `0` limpio · `2` alerta (`WARN`) o bloqueo (`BLOCK`, revisa `sev`) · `3` entrada invalida · `4` Rulepack vencido · `5` auth/plan · `6` fuente no verificable.
6. **Reglas juridicas**: cita siempre `fund` (`doc`, `art`, `dof`); jamas inventes articulos. Nunca presentes `compliance` como asesoria legal ni reemplaces al sujeto obligado (`e.firma`). Si `hso: true`, requiere revision y firma humana responsable.
