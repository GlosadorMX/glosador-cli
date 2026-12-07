"""Pruebas de OAuth 2.1 loopback PKCE, modo --structured y puente Tlacuilo sin shell."""

from __future__ import annotations

import hashlib
import base64
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from glosador_cli.auth import (
    OAuthSession,
    load_oauth_session,
    resolve_oauth_bearer,
    revoke_oauth_session,
    run_loopback_login,
    save_oauth_session,
)
from glosador_cli.mcp_client import GlosadorMcpClient, prune_server_bloat
from glosador_cli.tlacuilo_bridge import run_tlacuilo_cli, validate_tlacuilo_argv

ROOT = Path(__file__).resolve().parents[1]


def test_oauth_loopback_pkce_status_refresh_and_logout(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "glosador_home"
    monkeypatch.setenv("GLOSADOR_HOME", str(home))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_API_KEY", raising=False)
    monkeypatch.delenv("GLOSADOR_PROFILE", raising=False)

    seen: dict[str, Any] = {}

    def oauth_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://glosador.com.mx",
                    "authorization_endpoint": "https://glosador.com.mx/oauth/authorize",
                    "token_endpoint": "https://glosador.com.mx/oauth/token",
                    "registration_endpoint": "https://glosador.com.mx/oauth/register",
                    "revocation_endpoint": "https://glosador.com.mx/oauth/revoke",
                },
            )
        if path == "/oauth/register":
            body = json.loads(request.content.decode("utf-8"))
            seen["register_redirects"] = body["redirect_uris"]
            return httpx.Response(201, json={"client_id": "cli_test_id"})
        if path == "/oauth/token":
            form = parse_qs(request.content.decode("utf-8"))
            grant = (form.get("grant_type") or [""])[0]
            if grant == "authorization_code":
                verifier = form["code_verifier"][0]
                expected_ch = (
                    base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                    .rstrip(b"=")
                    .decode("ascii")
                )
                assert expected_ch == seen["code_challenge"]
                assert form["code"][0] == "auth_code_xyz"
                return httpx.Response(
                    200,
                    json={
                        "access_token": "jwt_access_1",
                        "refresh_token": "ref_tok_1",
                        "expires_in": 3600,
                        "scope": "mcp.read offline_access",
                    },
                )
            if grant == "refresh_token":
                assert form["refresh_token"][0] == "ref_tok_1"
                return httpx.Response(
                    200,
                    json={
                        "access_token": "jwt_access_2",
                        "refresh_token": "ref_tok_2",
                        "expires_in": 3600,
                        "scope": "mcp.read offline_access",
                    },
                )
        if path == "/oauth/revoke":
            seen["revoked"] = parse_qs(request.content.decode("utf-8")).get("token")
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(f"Ruta inesperada: {path}")

    transport = httpx.MockTransport(oauth_handler)

    def simulate_browser(auth_url: str) -> None:
        qs = parse_qs(urlparse(auth_url).query)
        seen["code_challenge"] = qs["code_challenge"][0]
        assert qs["code_challenge_method"][0] == "S256"
        cb = qs["redirect_uri"][0]
        # Simula al navegador redirigiendo con code y state al loopback efimero
        with httpx.Client() as browser_client:
            cb_resp = browser_client.get(cb, params={"code": "auth_code_xyz", "state": qs["state"][0]})
        assert cb_resp.status_code == 200

    sess = run_loopback_login(
        issuer="https://glosador.com.mx",
        open_browser=False,
        timeout=10.0,
        transport=transport,
        on_auth_url=simulate_browser,
    )
    assert sess.access_token == "jwt_access_1"
    saved = save_oauth_session(sess, profile_name="despacho_o")
    assert saved.is_file()

    # auth status y doctor nunca exponen el valor del token
    runner = CliRunner()
    assert runner.invoke(app, ["profile", "init", "despacho_o"]).exit_code == 0
    st = runner.invoke(app, ["auth", "status"])
    assert st.exit_code == 0
    assert "jwt_access_1" not in st.stdout
    assert "ref_tok_1" not in st.stdout
    st_data = json.loads(st.stdout)
    assert st_data["logged_in"] is True
    assert st_data["has_refresh_token"] is True

    doc = runner.invoke(app, ["doctor", "--fecha", "2026-12-05"])
    assert doc.exit_code == 0
    assert "jwt_access_1" not in doc.stdout
    assert json.loads(doc.stdout)["cloud"]["auth_ready"] is True

    # Auto-refresh cuando el token esta por expirar
    expiring = OAuthSession(
        issuer="https://glosador.com.mx",
        client_id="cli_test_id",
        scope="mcp.read offline_access",
        access_token="jwt_access_1",
        refresh_token="ref_tok_1",
        expires_at=int(time.time()) + 10,
        obtained_at=int(time.time()) - 3590,
    )
    save_oauth_session(expiring, profile_name="despacho_o")
    fresh_bearer = resolve_oauth_bearer(profile_name="despacho_o", transport=transport)
    assert fresh_bearer == "jwt_access_2"
    assert load_oauth_session("despacho_o").refresh_token == "ref_tok_2"  # type: ignore[union-attr]

    # GlosadorMcpClient usa OAuth bearer cuando no hay env/.env
    def mcp_and_oauth(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/mcp":
            assert request.headers.get("Authorization") == "Bearer jwt_access_2"
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] == "initialize":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
            if body["method"] == "notifications/initialized":
                return httpx.Response(202)
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"plans": []}}})
        return oauth_handler(request)

    with GlosadorMcpClient(profile_name="despacho_o", transport=httpx.MockTransport(mcp_and_oauth)) as client:
        assert client.call_tool("cuenta_ver_planes", {}) == {"plans": []}

    assert revoke_oauth_session(load_oauth_session("despacho_o"), transport=transport) is True  # type: ignore[arg-type]
    assert seen["revoked"] == ["ref_tok_2"]

    logout_res = runner.invoke(app, ["auth", "logout"])
    assert logout_res.exit_code == 0
    assert json.loads(logout_res.stdout)["deleted_local"] is True


def test_structured_mode_and_tlacuilo_bridge_whitelist(monkeypatch) -> None:
    raw_article = {
        "data": {
            "documento_id": "lfpiorpi",
            "articulo": "32",
            "citable": True,
            "content_contract": "ordered_legal_content.v1",
            "content": [{"type": "text", "text": "Tabla 2D y formula"}],
            "text_scope": "article",
            "glosador_url": "https://glosador.com.mx/lfpiorpi/32",
            "texto": "Texto aplanado",
            "embedding_v1": [0.2, 0.3],
            "raw_json": {"internal": True},
        },
        "text_delivery": {"truncated": False},
    }
    pruned = prune_server_bloat(raw_article)
    assert pruned["data"]["content_contract"] == "ordered_legal_content.v1"
    assert pruned["data"]["citable"] is True
    assert "embedding_v1" not in pruned["data"]
    assert "raw_json" not in pruned["data"]

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def call_tool(self, name: str, args: dict[str, Any], **_: Any) -> dict[str, Any]:
            return raw_article

    import glosador_cli.mcp_client as mc

    monkeypatch.setattr(mc, "GlosadorMcpClient", _FakeClient)
    runner = CliRunner()
    res = runner.invoke(app, ["--structured", "ley", "leer", "lfpiorpi", "--art", "32"])
    assert res.exit_code == 0
    out = json.loads(res.stdout)
    assert out["ok"] is True
    assert out["data"]["content_contract"] == "ordered_legal_content.v1"
    assert "embedding_v1" not in out["data"]

    # Lista blanca estricta de Tlacuilo
    assert validate_tlacuilo_argv(["ley", "leer", "lfpiorpi", "--art", "32"]) == ["ley", "leer", "lfpiorpi", "--art", "32"]
    assert validate_tlacuilo_argv(["biblioteca", "gestionar", "crear_carpeta", "--carpeta", "Fiscal"])
    assert validate_tlacuilo_argv(["radar", "gestionar", "crear", "--nombre", "UMA"])
    assert validate_tlacuilo_argv(["feedback", "enviar", "missing_result"])

    for forbidden in (
        ["profile", "list"],
        ["auth", "status"],
        ["install-skill"],
        ["sync", "lists", "--source", "x.json"],
        ["compliance", "check-tx", "--input", "examples/tx_apartado.json"],
        ["ley", "leer", "lfpiorpi", "--art", "32", "--out", "C:\\temp\\x.json"],
        ["ley", "leer-batch", "--input=secret.json"],
        ["biblioteca", "gestionar", "editar_nota", "--nota", "1"],
        ["radar", "gestionar", "pausar", "--regla-id", "1"],
    ):
        with pytest.raises(PermissionError):
            validate_tlacuilo_argv(forbidden)


def test_tlacuilo_bridge_subprocess_live_if_key_present() -> None:
    if not (os.getenv("GLOSADOR_API_KEY") or (ROOT / ".env").is_file()):
        pytest.skip("Sin GLOSADOR_API_KEY para smoke live del puente")
    from glosador_cli.mcp_client import _read_dotenv_key

    key = (os.getenv("GLOSADOR_API_KEY") or _read_dotenv_key()).strip()
    if not key:
        pytest.skip("Sin GLOSADOR_API_KEY")
    out = run_tlacuilo_cli(["ley", "leer", "lfpiorpi", "--art", "32"], bearer_token=key)
    assert out["ok"] is True
    assert out["data"]["citable"] is True
    assert "glosador_url" in out["data"]


def test_auth_status_and_doctor_remain_offline(tmp_path: Path, monkeypatch) -> None:
    def _deny_socket(*args, **kwargs):
        raise RuntimeError("No sockets permitidos en auth status")

    monkeypatch.setattr(socket, "socket", _deny_socket)
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "glosador_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)

    runner = CliRunner()
    assert runner.invoke(app, ["auth", "status"]).exit_code == 0
    assert runner.invoke(app, ["doctor", "--fecha", "2026-12-05"]).exit_code == 0
    assert "httpx" not in sys.modules
