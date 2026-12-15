"""Compatibilidad estricta de firmas publicas lex_core, OAuth 401 refresh y sync autenticado."""

from __future__ import annotations

import hashlib
import inspect
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from typer.testing import CliRunner

import lex_core
from glosador_cli.app import app
from glosador_cli.auth import DEFAULT_CLI_CLIENT_ID, OAuthSession, authenticated_get, run_loopback_login, save_oauth_session
from glosador_cli.mcp_client import GlosadorMcpClient
from lex_core.rulepack import RulepackStaleError, load_rulepack
from lex_core.screening import _FUND_CATALOG, normalize_rfc, screen_target
from lex_core.models import ScreenTarget


def test_frozen_lex_core_public_contract() -> None:
    for sym in (
        "screen_target",
        "ScreenTarget",
        "load_rulepack",
        "RulepackStaleError",
        "normalize_rfc",
    ):
        assert hasattr(lex_core, sym)

    sig = inspect.signature(screen_target)
    params = list(sig.parameters.keys())
    assert params[:3] == ["target", "watchlists", "rp"]
    assert sig.parameters["threshold"].default == 0.78
    assert sig.parameters["fecha"].default is None

    for key in ("cff:69-B", "cff:69-B_Bis", "cff:49_Bis", "cff:69", "lfpiorpi:18", "lfpiorpi:38"):
        assert key in _FUND_CATALOG

    assert normalize_rfc(" xaxx-010101-000 ") == "XAXX010101000"
    assert isinstance(ScreenTarget(nombre="Prueba SA"), ScreenTarget)
    rp = load_rulepack()
    assert rp.version == "2026.12.01"


def test_oauth_first_party_client_id_resource_and_401_refresh(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "glosador_home"
    monkeypatch.setenv("GLOSADOR_HOME", str(home))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_API_KEY", raising=False)

    seen_auth_qs: dict[str, list[str]] = {}
    seen_mcp_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://glosador.com.mx",
                    "authorization_endpoint": "https://glosador.com.mx/oauth/authorize",
                    "token_endpoint": "https://glosador.com.mx/oauth/token",
                },
            )
        if path == "/oauth/token":
            form = parse_qs(request.content.decode("utf-8"))
            grant = (form.get("grant_type") or [""])[0]
            assert form["client_id"] == [DEFAULT_CLI_CLIENT_ID]
            if grant == "authorization_code":
                assert form["resource"] == ["https://glosador.com.mx/mcp"]
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok_initial_1",
                        "refresh_token": "ref_1",
                        "expires_in": 3600,
                    },
                )
            if grant == "refresh_token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok_refreshed_2",
                        "refresh_token": "ref_2",
                        "expires_in": 3600,
                    },
                )
        if path == "/mcp":
            auth_hdr = request.headers.get("Authorization", "")
            seen_mcp_tokens.append(auth_hdr)
            if auth_hdr == "Bearer tok_initial_1":
                return httpx.Response(401, json={"error": "token_expired"})
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] == "initialize":
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
            if body["method"] == "notifications/initialized":
                return httpx.Response(202)
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"plans": []}}})
        if path == "/api/cli/watchlists/latest.json":
            auth_hdr = request.headers.get("Authorization", "")
            if auth_hdr == "Bearer tok_initial_1":
                return httpx.Response(401)
            assert auth_hdr == "Bearer tok_refreshed_2"
            if request.headers.get("If-None-Match") == '"etag-v1"':
                return httpx.Response(304, headers={"ETag": '"etag-v1"'})
            entries = [
                {
                    "lista": "SAT_69B",
                    "estatus": "definitivo",
                    "rfc": "EFOS800101AA1",
                    "nombre": "Efos Demo SA",
                    "aliases": [],
                    "oficio_dof": "500-05",
                    "fecha_dof": "2026-12-01",
                    "fund_ref": "cff:69-B",
                }
            ]
            body = json.dumps(
                {
                    "schema_version": "glosador.watchlist_snapshot.v1",
                    "version": "2026.12.14",
                    "generated_at_cdmx": "2026-12-14T18:00:00-06:00",
                    "sha256": hashlib.sha256(json.dumps(entries, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")).hexdigest(),
                    "jurisdicciones_riesgo": {},
                    "entries": entries,
                }
            ).encode("utf-8")
            return httpx.Response(
                200,
                content=body,
                headers={
                    "ETag": '"etag-v1"',
                    "X-Snapshot-File-SHA256": hashlib.sha256(body).hexdigest(),
                },
            )
        raise AssertionError(f"Ruta inesperada: {path}")

    transport = httpx.MockTransport(handler)

    def sim_browser(auth_url: str) -> None:
        qs = parse_qs(urlparse(auth_url).query)
        seen_auth_qs.update(qs)
        with httpx.Client() as c:
            r = c.get(qs["redirect_uri"][0], params={"code": "c1", "state": qs["state"][0]})
        assert r.status_code == 200

    sess = run_loopback_login(open_browser=False, timeout=10.0, transport=transport, on_auth_url=sim_browser)
    assert sess.client_id == "glosador-cli"
    assert seen_auth_qs["client_id"] == ["glosador-cli"]
    assert seen_auth_qs["resource"] == ["https://glosador.com.mx/mcp"]
    save_oauth_session(sess, home=home)

    # MCP auto-refresh 1x ante HTTP 401
    with GlosadorMcpClient(transport=transport) as client:
        assert client.call_tool("cuenta_ver_planes", {}) == {"plans": []}
    assert "Bearer tok_initial_1" in seen_mcp_tokens
    assert "Bearer tok_refreshed_2" in seen_mcp_tokens

    # authenticated_get con 401 -> refresh 1x y luego ETag -> 304
    stale_sess = OAuthSession(
        issuer="https://glosador.com.mx",
        client_id="glosador-cli",
        access_token="tok_initial_1",
        refresh_token="ref_1",
        expires_at=int(time.time()) + 1800,
        obtained_at=int(time.time()),
    )
    save_oauth_session(stale_sess, home=home)
    st1, raw1, hdrs1 = authenticated_get(
        "https://glosador.com.mx/api/cli/watchlists/latest.json",
        require_auth=True,
        home=home,
        transport=transport,
    )
    assert st1 == 200
    assert hdrs1["x-snapshot-file-sha256"] == hashlib.sha256(raw1).hexdigest()
    st2, raw2, _ = authenticated_get(
        "https://glosador.com.mx/api/cli/watchlists/latest.json",
        etag=hdrs1["etag"],
        require_auth=True,
        home=home,
        transport=transport,
    )
    assert st2 == 304 and raw2 == b""


def test_listas_verificar_alias_invokes_revision_kyc(monkeypatch) -> None:
    called: list[tuple[str, dict]] = []

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def call_tool(self, name: str, args: dict, **_: object) -> dict:
            called.append((name, args))
            return {"data": {"ok": True, "severidad": "INFO", "codigo": "ALLOWED", "coincidencias": []}}

    import glosador_cli.mcp_client as mc

    monkeypatch.setattr(mc, "GlosadorMcpClient", _FakeClient)
    runner = CliRunner()
    res = runner.invoke(app, ["listas", "verificar", "Empresa Sana SA", "--rfc", "ESA200101XX1"])
    assert res.exit_code == 0, res.stdout
    assert called[0][0] == "revision_kyc"
    assert called[0][1]["rfc"] == "ESA200101XX1"
