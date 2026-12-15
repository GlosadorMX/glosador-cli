# Glosador CLI (`glosador-cli`)

**Glosador CLI** es el repositorio oficial **Open Source (`Apache-2.0`)** de [Glosador](https://glosador.com.mx) para desarrolladores, agentes de IA, auditores, peritos e integradores de CRM. Reúne en un solo paquete auditable:

1. **Verificador Criptográfico Post-Cuántico y Árbol de Merkle `SHA-384` (`glosador verify-cert` / `lex_core.crypto_seal`):** verificación matemática **100 % offline** de certificados `.glosador-cert.json` bajo el esquema híbrido **`HYBRID-ED25519-MLDSA65-SHA384`** (`Ed25519` RFC 8032 `AND` **`ML-DSA-65`** **NIST FIPS 204**, encadenado a llave raíz **`Ed25519 + ML-DSA-87` `SHA-512`**) y prueba de inclusión en Árbol de Merkle **`SHA-384`** con separación de dominios (`0x00` hojas / `0x01` nodos, RFC 6962 y perfil CNSA 2.0).
2. **Sidecar Docker y Conector CRM Cero-PII (`Dockerfile.sidecar` + `glosador compliance crm-serve`):** microservicio HTTP auditable línea por línea para evaluar prospectos y operaciones dentro de la red privada del cliente (**`0` bytes de PII salen a la nube**), aplicando el **Semáforo Opaco (`Art. 38 LFPIORPI`)** hacia el CRM comercial (`ALLOWED`, `REVIEW`, `BLOCKED`) y despachando hallazgos firmados con `HMAC-SHA256` exclusivamente al canal jurídico.
3. **Glosador CLI para Investigación Jurídica y Compliance Determinista (`glosador`):** acceso por OAuth 2.1 (`PKCE S256`) o `GLOSADOR_API_KEY` a las **12 herramientas** de `https://mcp.glosador.com.mx/mcp` (legislación federal y estatal, DOF individual y en lote, jurisprudencia SJF, `revision_kyc`, Biblioteca y Radar) más motor local determinista (`lex_core`).

> **Advertencia jurídica:** herramienta auxiliar determinista. Todos los dictámenes devuelven `"hso": true` (*Human Sign-Off*) y fundamentos verificables (`"fund"`); no sustituyen asesoría legal ni la presentación de avisos bajo responsabilidad del sujeto obligado. Los cortes vivos de listas, parámetros dinámicos y paquetes verticales adicionales requieren una suscripción activa en [glosador.com.mx](https://glosador.com.mx).

---

## 1. Instalación rápida

Requiere **Python `>= 3.11`**.

```bash
# Con uv (recomendado para instalar el binario global `glosador` aislado)
uv tool install glosador-cli

# O con pip estándar
pip install glosador-cli

# Desde código fuente (desarrollo y auditoría)
git clone https://github.com/GlosadorMX/glosador-cli.git
cd glosador-cli
pip install -e ".[dev]"
```

Verifica el entorno local sin conexión a red:

```bash
glosador doctor
glosador --version
glosador schema
glosador install-skill --target agents
```

---

## 2. Verificación Offline de Certificados Post-Cuánticos (`verify-cert`)

Cualquier auditor, contraparte, juez o perito puede comprobar sin conexión a internet y sin cuenta en Glosador que un certificado `.glosador-cert.json` no ha sido alterado y fue emitido dentro de un Árbol de Merkle `SHA-384` firmado por Glosador:

```bash
# Verificación criptográfica del sello híbrido (Ed25519 + ML-DSA-65 FIPS 204) y prueba Merkle SHA-384
glosador verify-cert expediente.glosador-cert.json --roots glosador-keys.json

# Apertura opcional del compromiso salado SHA-384 (prueba que el sello corresponde a un RFC/nombre sin PII en el certificado público)
glosador verify-cert expediente.glosador-cert.json --roots glosador-keys.json \
  --rfc XAXX010101000 --nombre "Empresa Ejemplo SA de CV" --salt <hex_96_chars>
```

Consulta [`SECURITY.md`](./SECURITY.md) para el detalle del protocolo criptográfico CNSA 2.0 / FIPS 204 y del Notario Ciego (`SHA-384`).

---

## 3. Sidecar CRM Cero-PII (`Dockerfile.sidecar` / `crm-serve`)

Diseñado para desarrolladores inmobiliarios, financieras y socios de software CRM que requieren evaluación regulatoria instantánea sin transmitir nombres ni RFCs fuera de su VPC:

```bash
# Levantar en loopback local
glosador compliance crm-serve --host 127.0.0.1 --port 8787

# O en contenedor Docker aislado (requiere GLOSADOR_CRM_WEBHOOK_TOKEN si escucha en interfaz privada)
docker build -f Dockerfile.sidecar -t glosador-sidecar .
docker run --rm -p 8787:8787 \
  -e GLOSADOR_CRM_WEBHOOK_TOKEN="secreto_interno_vpc" \
  -e GLOSADOR_LEGAL_WEBHOOK_URL="https://legal-interno.ejemplo/hooks/glosador" \
  -e GLOSADOR_LEGAL_WEBHOOK_SECRET="secreto_hmac_area_juridica" \
  glosador-sidecar
```

- `POST /v1/crm/evaluate?crm_format=custom&mode=crm_only`: recibe el evento del CRM (`hubspot`, `salesforce`, `zoho`, `pipedrive` o `custom`), evalúa en `< 10 ms` y responde al CRM únicamente el `crm_patch` opaco (`ALLOWED` | `REVIEW` | `BLOCKED` + folio `aud_*`) conforme al **`Art. 38 LFPIORPI`**.

---

## 4. Autenticación y Consulta Jurídica / KYC en Glosador (`MCP`)

```bash
# 1) Inicio de sesión OAuth 2.1 en navegador (PKCE S256, reutiliza tu cuenta de glosador.com.mx)
glosador auth login
glosador auth status

# 2) Legislación, DOF (puntual o lote), Jurisprudencia SJF y Revisión KYC
glosador ley buscar "LFPIORPI" --limit 5
glosador ley estructura lfpiorpi
glosador ley leer lfpiorpi --art 32 --fraccion I
glosador ley leer-batch lfpiorpi:32 cff:69-B:I
glosador dof consultar "UMA 2026" --fecha 2026-01-01..2026-12-31
glosador dof consultar-batch --input lote_dof.json
glosador juris consultar "beneficiario controlador" --limit 5
glosador kyc revisar --rfc XAXX010101000 --nombre "Persona o Empresa"

# 3) Sincronización autenticada de cortes firmados para ejecución local/Sidecar
glosador sync lists --source https://glosador.com.mx/api/cli/watchlists/latest.json
```

---

## 5. Evaluación Determinista Local (`glosador compliance`)

Todos los subcomandos de `glosador compliance` corren **100 % en memoria local (`0` sockets, `0` imports de `httpx`)**:

| Comando | Qué evalúa |
| :--- | :--- |
| `glosador compliance cite [ref \| --list]` | Artículos congelados en `corpus/` con verificación `SHA-256` (`< 5 ms`). |
| `glosador compliance rulepack-verify [--fecha YYYY-MM-DD]` | Vigencia bitemporal (`[vigencia_inicio, vigencia_fin)`) e integridad del Rulepack. |
| `glosador compliance check-tx --input <json>` | Umbral LFPIORPI (`8,025 UMA`), acumulación móvil de `6` meses y tope de efectivo (`Art. 32`). |
| `glosador compliance check-fiscal --input <json>` | Prorrateo de IVA habitacional/comercial y deducibilidad de efectivo LISR. |
| `glosador compliance check-screen --input <json>` | Cruce local exacto y difuso contra listas SAT CFF (`69`, `69-B`, `69-B Bis`, `49 Bis`), `OFAC`, `ONU`, `PDN` y `Banco Mundial`. |
| `glosador compliance check-bc --input <json>` | Beneficiario Controlador en cadenas societarias y fideicomisos (`> 15%` CFF vs. `> 25%` LFPIORPI). |
| `glosador compliance check-crm --input <json>` | Auditoría unificada de lote CRM con Semáforo Opaco (`Art. 38 LFPIORPI`). |
| `glosador compliance check-nom247 --input <json>` | Requisitos `NOM-247-SE-2021` / `LFPC` en preventa habitacional. |
| `glosador compliance check-privacidad --input <json>` | Consentimiento y deberes `LFPDPPP` / `RLFPDPPP`. |

---

## 6. Códigos de salida (`ExitCode`) y Pruebas

| Código | Constante | Significado |
| :---: | :--- | :--- |
| `0` | `OK` | Operación, consulta o certificado válido (`ok: true`). |
| `2` | `ALERT` | Alerta preventiva (`WARN`) o bloqueo normativo (`BLOCK`). |
| `3` | `INVALID_INPUT` | Entrada inválida, JSON malformado o error de uso CLI. |
| `4` | `RULEPACK_STALE` | Fecha evaluada fuera de la vigencia bitemporal del Rulepack. |
| `5` | `AUTH_ERROR` | Sin sesión OAuth / `GLOSADOR_API_KEY` o límite de plan en comandos remotos. |
| `6` | `SOURCE_UNVERIFIABLE` | Firma PQC / prueba Merkle `SHA-384` inválida, raíz no confiable o fuente remota inalcanzable. |

```bash
pytest -q
```

Documentación adicional: [`SECURITY.md`](./SECURITY.md), [`docs/ARQUITECTURA.md`](./docs/ARQUITECTURA.md), [`docs/MAPA_CLI_Y_RULEPACKS.md`](./docs/MAPA_CLI_Y_RULEPACKS.md).

## Licencia

Distribuido bajo licencia **Apache License 2.0** ([`LICENSE`](./LICENSE)). Copyright © 2026 Glosador, S. de R.L. de C.V. Las marcas y logotipos de **Glosador** no quedan licenciados bajo Apache 2.0 (Sección 6).
