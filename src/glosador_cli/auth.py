"""Autenticacion OAuth 2.1 (PKCE S256 + loopback RFC 8252) para `glosador-cli`.

Importa `httpx` unicamente dentro de funciones de red para preservar el
aislamiento offline de `compliance`, `profile`, `doctor`, `install-skill` y `schema`.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from pydantic import BaseModel, ConfigDict, field_validator

from glosador_cli.profiles import get_glosador_home, validate_profile_name

DEFAULT_OAUTH_ISSUER = "https://glosador.com.mx"
DEFAULT_CLI_CLIENT_ID = "glosador-cli"
DEFAULT_OAUTH_SCOPE = "mcp.read offline_access"
WRITE_OAUTH_SCOPE = "mcp.read mcp.write offline_access"
AUTH_SCHEMA_VERSION = "glosador.oauth_session.v1"


def _validate_issuer(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    if not cleaned.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError(
            "issuer OAuth invalido: debe iniciar con https://, http://localhost o http://127.0.0.1."
        )
    return cleaned


class OAuthSession(BaseModel):
    """Sesion OAuth local aislada fuera de profile.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = AUTH_SCHEMA_VERSION
    issuer: str = DEFAULT_OAUTH_ISSUER
    client_id: str
    scope: str = DEFAULT_OAUTH_SCOPE
    access_token: str
    refresh_token: str | None = None
    expires_at: int
    token_type: str = "Bearer"
    obtained_at: int

    @field_validator("issuer")
    @classmethod
    def _check_issuer(cls, value: str) -> str:
        return _validate_issuer(value)


def _session_key(profile_name: str | None) -> str:
    if profile_name and profile_name.strip():
        return validate_profile_name(profile_name)
    return "default"


def auth_session_path(profile_name: str | None = None, home: Path | None = None) -> Path:
    root = home or get_glosador_home()
    return root / "auth" / f"{_session_key(profile_name)}.json"


def load_oauth_session(
    profile_name: str | None = None, home: Path | None = None
) -> OAuthSession | None:
    path = auth_session_path(profile_name, home)
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return OAuthSession.model_validate(raw)


def save_oauth_session(
    session: OAuthSession, profile_name: str | None = None, home: Path | None = None
) -> Path:
    path = auth_session_path(profile_name, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(session.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def delete_oauth_session(profile_name: str | None = None, home: Path | None = None) -> bool:
    path = auth_session_path(profile_name, home)
    if path.is_file():
        path.unlink()
        return True
    return False


def session_status_dict(
    session: OAuthSession | None, *, profile_name: str | None = None, home: Path | None = None
) -> dict[str, Any]:
    """Resumen no secreto de sesion OAuth (jamas expone access/refresh tokens)."""
    path = auth_session_path(profile_name, home)
    if session is None:
        return {
            "logged_in": False,
            "path": str(path),
            "issuer": None,
            "client_id": None,
            "scope": None,
            "expires_at": None,
            "expired": None,
            "has_refresh_token": False,
        }
    now = int(time.time())
    return {
        "logged_in": True,
        "path": str(path),
        "issuer": session.issuer,
        "client_id": session.client_id,
        "scope": session.scope,
        "expires_at": session.expires_at,
        "expired": now >= session.expires_at,
        "has_refresh_token": bool(session.refresh_token),
    }


def generate_pkce_pair() -> tuple[str, str]:
    """Genera (code_verifier, code_challenge S256) segun RFC 7636."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def discover_oauth_metadata(issuer: str, client: Any) -> dict[str, str]:
    base = _validate_issuer(issuer)
    defaults = {
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
    }
    try:
        resp = client.get(f"{base}/.well-known/oauth-authorization-server")
        if resp.status_code == 200:
            doc = resp.json()
            if isinstance(doc, dict):
                for key in tuple(defaults):
                    if isinstance(doc.get(key), str) and doc[key].strip():
                        defaults[key] = doc[key].strip()
    except Exception:
        pass
    return defaults


def register_public_cli_client(
    registration_endpoint: str,
    redirect_uri: str,
    scope: str,
    client: Any,
) -> str:
    resp = client.post(
        registration_endpoint,
        json={
            "client_name": "glosador-cli",
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": scope,
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Error registrando cliente OAuth (HTTP {resp.status_code}).")
    data = resp.json()
    cid = str(data.get("client_id") or "").strip()
    if not cid:
        raise RuntimeError("El servidor OAuth no devolvio client_id en /oauth/register.")
    return cid


def run_loopback_login(
    *,
    issuer: str = DEFAULT_OAUTH_ISSUER,
    scope: str = DEFAULT_OAUTH_SCOPE,
    client_id: str | None = None,
    use_dcr: bool = False,
    resource: str | None = None,
    open_browser: bool = True,
    timeout: float = 180.0,
    transport: Any = None,
    on_auth_url: Any = None,
) -> OAuthSession:
    """Ejecuta flujo OAuth 2.1 PKCE S256 via navegador y callback local RFC 8252."""
    import httpx

    clean_issuer = _validate_issuer(issuer)
    verifier, challenge = generate_pkce_pair()
    expected_state = secrets.token_urlsafe(32)
    result: dict[str, str] = {}
    done = threading.Event()

    class _CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            err = (qs.get("error") or [""])[0]
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            if err:
                result["error"] = err
                body = f"<html><body><h2>Autorizacion rechazada: {html.escape(err)}</h2></body></html>"
                status = 400
            elif state != expected_state or not code:
                result["error"] = "state_or_code_invalid"
                body = "<html><body><h2>Error de validacion OAuth (state/code).</h2></body></html>"
                status = 400
            else:
                result["code"] = code
                body = (
                    "<html><body><h2>Sesion autorizada en Glosador CLI.</h2>"
                    "<p>Ya puedes cerrar esta pestana y regresar a la terminal.</p></body></html>"
                )
                status = 200
            raw_html = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw_html)))
            self.end_headers()
            self.wfile.write(raw_html)
            done.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        with httpx.Client(timeout=20.0, transport=transport) as client:
            meta = discover_oauth_metadata(clean_issuer, client)
            effective_resource = (resource or f"{clean_issuer}/mcp").strip()
            if client_id and client_id.strip():
                effective_cid = client_id.strip()
            elif use_dcr:
                effective_cid = register_public_cli_client(
                    meta["registration_endpoint"], redirect_uri, scope, client
                )
            else:
                effective_cid = DEFAULT_CLI_CLIENT_ID
            auth_query = urlencode(
                {
                    "response_type": "code",
                    "client_id": effective_cid,
                    "redirect_uri": redirect_uri,
                    "scope": scope,
                    "resource": effective_resource,
                    "state": expected_state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
            auth_url = f"{meta['authorization_endpoint']}?{auth_query}"
            if on_auth_url is not None:
                on_auth_url(auth_url)
            if open_browser:
                webbrowser.open(auth_url)

            if not done.wait(timeout=timeout):
                raise TimeoutError("Tiempo de espera agotado esperando callback OAuth del navegador.")
            if result.get("error"):
                raise PermissionError(f"Autorizacion OAuth fallida: {result['error']}")

            token_resp = client.post(
                meta["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": result["code"],
                    "redirect_uri": redirect_uri,
                    "client_id": effective_cid,
                    "code_verifier": verifier,
                    "resource": effective_resource,
                },
            )
            if token_resp.status_code >= 400:
                raise PermissionError(f"Error canjeando codigo OAuth (HTTP {token_resp.status_code}).")
            tok = token_resp.json()
    finally:
        server.shutdown()
        server.server_close()

    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise RuntimeError("El servidor OAuth no devolvio access_token.")
    now = int(time.time())
    ttl = int(tok.get("expires_in") or 3600)
    return OAuthSession(
        issuer=clean_issuer,
        client_id=effective_cid,
        scope=str(tok.get("scope") or scope),
        access_token=access,
        refresh_token=(str(tok["refresh_token"]).strip() if tok.get("refresh_token") else None),
        expires_at=now + max(ttl, 1),
        token_type=str(tok.get("token_type") or "Bearer"),
        obtained_at=now,
    )


def refresh_oauth_session(
    session: OAuthSession,
    *,
    profile_name: str | None = None,
    home: Path | None = None,
    transport: Any = None,
) -> OAuthSession:
    """Rota access/refresh token usando grant_type=refresh_token."""
    import httpx

    if not session.refresh_token:
        raise PermissionError("La sesion OAuth expiro y no tiene refresh_token.")

    with httpx.Client(timeout=20.0, transport=transport) as client:
        meta = discover_oauth_metadata(session.issuer, client)
        resp = client.post(
            meta["token_endpoint"],
            data={
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token,
                "client_id": session.client_id,
            },
        )
        if resp.status_code >= 400:
            raise PermissionError(f"Error renovando sesion OAuth (HTTP {resp.status_code}).")
        tok = resp.json()

    access = str(tok.get("access_token") or "").strip()
    if not access:
        raise RuntimeError("La renovacion OAuth no devolvio access_token.")
    now = int(time.time())
    ttl = int(tok.get("expires_in") or 3600)
    updated = OAuthSession(
        issuer=session.issuer,
        client_id=session.client_id,
        scope=str(tok.get("scope") or session.scope),
        access_token=access,
        refresh_token=(
            str(tok["refresh_token"]).strip() if tok.get("refresh_token") else session.refresh_token
        ),
        expires_at=now + max(ttl, 1),
        token_type=str(tok.get("token_type") or "Bearer"),
        obtained_at=now,
    )
    save_oauth_session(updated, profile_name=profile_name, home=home)
    return updated


def revoke_oauth_session(session: OAuthSession, *, transport: Any = None) -> bool:
    """Revoca el refresh token en el servidor OAuth (best-effort)."""
    import httpx

    token_to_revoke = session.refresh_token or session.access_token
    if not token_to_revoke:
        return False
    try:
        with httpx.Client(timeout=10.0, transport=transport) as client:
            meta = discover_oauth_metadata(session.issuer, client)
            resp = client.post(
                meta["revocation_endpoint"],
                data={"token": token_to_revoke, "client_id": session.client_id},
            )
            return resp.status_code < 400
    except Exception:
        return False


def resolve_oauth_bearer(
    profile_name: str | None = None,
    *,
    home: Path | None = None,
    transport: Any = None,
) -> str | None:
    """Devuelve access_token valido (renovando si faltan < 60s) o None."""
    try:
        session = load_oauth_session(profile_name=profile_name, home=home)
    except Exception:
        return None
    if session is None:
        return None
    now = int(time.time())
    if now + 60 < session.expires_at:
        return session.access_token
    if not session.refresh_token:
        return None
    try:
        refreshed = refresh_oauth_session(
            session, profile_name=profile_name, home=home, transport=transport
        )
        return refreshed.access_token
    except Exception:
        return None


def authenticated_get(
    url: str,
    *,
    profile_name: str | None = None,
    api_key_env: str = "GLOSADOR_API_KEY",
    etag: str | None = None,
    require_auth: bool = False,
    timeout: float = 20.0,
    home: Path | None = None,
    transport: Any = None,
) -> tuple[int, bytes, dict[str, str]]:
    """GET HTTPS con Bearer (API key u OAuth), If-None-Match y refresh 1x en HTTP 401."""
    import httpx
    from glosador_cli.mcp_client import _read_dotenv_key

    env_token = (os.getenv(api_key_env, "").strip() or _read_dotenv_key(api_key_env)).strip()
    uses_oauth = not bool(env_token)
    token = env_token or (
        resolve_oauth_bearer(profile_name=profile_name, home=home, transport=transport) or ""
    ).strip()

    if require_auth and not token:
        raise PermissionError(
            f"{api_key_env} no definida ni hay sesion OAuth activa (ejecuta 'glosador auth login')."
        )

    refreshed_once = False
    with httpx.Client(timeout=timeout, transport=transport, follow_redirects=True) as client:
        for _ in range(2):
            headers: dict[str, str] = {"Accept": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if etag and etag.strip():
                headers["If-None-Match"] = etag.strip()
            resp = client.get(url, headers=headers)
            if resp.status_code == 401 and uses_oauth and not refreshed_once:
                refreshed_once = True
                sess = load_oauth_session(profile_name=profile_name, home=home)
                if sess is not None and sess.refresh_token:
                    try:
                        updated = refresh_oauth_session(
                            sess, profile_name=profile_name, home=home, transport=transport
                        )
                        token = updated.access_token
                        continue
                    except Exception:
                        pass
            if resp.status_code in (401, 403):
                raise PermissionError(f"Acceso denegado en {url} (HTTP {resp.status_code}).")
            if resp.status_code == 304:
                return 304, b"", {k.lower(): v for k, v in resp.headers.items()}
            resp.raise_for_status()
            return resp.status_code, resp.content, {k.lower(): v for k, v in resp.headers.items()}
    raise PermissionError(f"No se pudo autenticar descarga desde {url}.")
