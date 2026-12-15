# Política de Seguridad, Privacidad Cero-PII y Verificación Post-Cuántica — Glosador CLI

**Glosador CLI** (`glosador-cli`) es código abierto bajo licencia **Apache 2.0** para que equipos de seguridad (CISOs), auditores, peritos, desarrolladores de CRM y sujetos obligados puedan inspeccionar y verificar de manera independiente tres garantías técnicas:

## 1. Aislamiento Cero-PII y Semáforo Opaco (`Art. 38 LFPIORPI`)

- **Ejecución local y Sidecar (`glosador compliance ...` y `Dockerfile.sidecar`):** los módulos de evaluación determinista (`lex_core`) operan 100 % en memoria local sin importar clientes HTTP (`httpx`). En modo Sidecar dentro de la nube del cliente, ningún nombre, RFC, CURP ni grafo accionario se transmite a servidores de Glosador.
- **Separación de canales (`Art. 38 LFPIORPI`):** `crm_patch` / `public_gate` devuelve exclusivamente `ALLOWED`, `REVIEW` o `BLOCKED` con mensaje neutro para el sistema comercial, reservando los códigos normativos y coincidencias para `compliance_channel` (o webhook firmado con HMAC-SHA256 hacia el área jurídica).
- **Lista de Personas Bloqueadas (UIF LPB):** información reservada por ley; Glosador jamás la redistribuye en la nube. Cada sujeto obligado puede cruzar su propio archivo local en su infraestructura.

## 2. Sello Criptográfico Híbrido Post-Cuántico y Árbol de Merkle `SHA-384` (CNSA 2.0 / FIPS 204)

- **Esquema híbrido (`HYBRID-ED25519-MLDSA65-SHA384`):** todo certificado `.glosador-cert.json` exige la validez simultánea (`AND`) de `Ed25519` (RFC 8032) y **`ML-DSA-65`** (estándar post-cuántico **NIST FIPS 204**, Categoría 3 / 192 bits) sobre JSON canónico (RFC 8785) digerido con **`SHA-384`**, encadenado a una llave raíz *offline* **`Ed25519 + ML-DSA-87` (`SHA-512`)**.
- **Árbol de Merkle `SHA-384` con separación de dominios (RFC 6962):** las hojas usan prefijo `0x00` y los nodos internos `0x01` con `SHA-384`, impidiendo ataques de segunda preimagen y antedatado (*non-backdating*).
- **Notario Ciego:** para obtener un sello de autoridad de Glosador desde un entorno privado, el cliente envía únicamente el digest `SHA-384` de 48 bytes (compromiso salado `SHA-384(salt || rfc || nombre)`), sin revelar datos personales.
- **Verificación 100 % offline a largo plazo:** `glosador verify-cert <certificado.json>` valida sin conexión a internet la cadena de llaves, ambas firmas híbridas, la prueba de inclusión en el Árbol de Merkle y, si está presente, la apertura del compromiso salado.

## 3. Reporte Responsable de Vulnerabilidades

Por favor **no abras issues públicos** con vulnerabilidades de seguridad o credenciales reales. Reporta cualquier hallazgo directamente a **`soporte@glosador.com.mx`** con el asunto `[SECURITY] glosador-cli`.
