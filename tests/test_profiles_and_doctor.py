"""Pruebas de perfiles locales aislados, seguridad sin secretos y `glosador doctor`."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from glosador_cli.mcp_client import AuthError, GlosadorMcpClient

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(
    args: list[str], *, home: Path, env_override: dict[str, str | None] | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("GLOSADOR_API_KEY", None)
    env.pop("GLOSADOR_PROFILE", None)
    env["GLOSADOR_NO_DOTENV"] = "1"
    env["GLOSADOR_HOME"] = str(home)
    if env_override:
        for k, v in env_override.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, "-m", "glosador_cli.app", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_zero_config_show_and_profile_lifecycle(tmp_path: Path) -> None:
    home = tmp_path / "glosador_home"

    # Modo zero-config cuando no existen perfiles ni active.json
    zero = _run_cli(["profile", "show"], home=home)
    assert zero.returncode == 0
    zero_data = json.loads(zero.stdout)
    assert zero_data["mode"] == "zero-config"
    assert zero_data["active_profile"] is None

    # Crear perfil despacho_a (activo) y despacho_b (no activo)
    init_a = _run_cli(
        ["profile", "init", "despacho_a", "--stance", "conservadora", "--watchlists-mode", "auto"],
        home=home,
    )
    assert init_a.returncode == 0
    data_a = json.loads(init_a.stdout)
    assert data_a["profile"] == "despacho_a"
    assert data_a["active"] is True
    assert Path(data_a["path"]).is_file()

    init_b = _run_cli(
        [
            "profile",
            "init",
            "despacho_b",
            "--stance",
            "literal",
            "--api-key-env",
            "GLOSADOR_KEY_B",
            "--no-activate",
        ],
        home=home,
    )
    assert init_b.returncode == 0
    assert json.loads(init_b.stdout)["active"] is False

    # Sobreescribir sin --overwrite falla con INVALID_INPUT (3)
    dup = _run_cli(["profile", "init", "despacho_a"], home=home)
    assert dup.returncode == 3
    assert json.loads(dup.stdout)["code"] == "PROFILE_EXISTS"

    # Listado y cambio de perfil activo
    listed = _run_cli(["profile", "list"], home=home)
    assert listed.returncode == 0
    listed_data = json.loads(listed.stdout)
    assert listed_data["active_profile"] == "despacho_a"
    assert [it["name"] for it in listed_data["items"]] == ["despacho_a", "despacho_b"]

    switched = _run_cli(["profile", "use", "despacho_b"], home=home)
    assert switched.returncode == 0
    assert json.loads(switched.stdout)["active_profile"] == "despacho_b"

    shown_b = _run_cli(["profile", "show"], home=home)
    assert shown_b.returncode == 0
    shown_b_data = json.loads(shown_b.stdout)
    assert shown_b_data["name"] == "despacho_b"
    assert shown_b_data["stance"] == "literal"
    assert shown_b_data["api_key_env"] == "GLOSADOR_KEY_B"

    # Error si se pide perfil inexistente
    missing = _run_cli(["profile", "show", "no_existe"], home=home)
    assert missing.returncode == 3
    assert json.loads(missing.stdout)["code"] == "INVALID_PROFILE"


@pytest.mark.parametrize(
    "bad_args",
    [
        ["profile", "init", "../escape"],
        ["profile", "init", "con espacios"],
        ["profile", "init", "bad/slash"],
        ["profile", "init", "ok_name", "--api-key-env", "glosador_sk_secreto_123"],
        ["profile", "init", "ok_name", "--api-key-env", "GLOSADOR_SK_123"],
        ["profile", "init", "ok_name", "--api-key-env", "minuscula_invalida"],
        ["profile", "init", "ok_name", "--mcp-url", "http://ejemplo-inseguro.com/mcp"],
    ],
)
def test_profile_rejects_traversal_secrets_and_insecure_url(
    tmp_path: Path, bad_args: list[str]
) -> None:
    home = tmp_path / "glosador_home"
    res = _run_cli(bad_args, home=home)
    assert res.returncode == 3
    assert json.loads(res.stdout)["code"] == "INVALID_PROFILE"


def test_profile_watchlist_and_stance_isolation(tmp_path: Path) -> None:
    home = tmp_path / "glosador_home"
    assert _run_cli(
        ["profile", "init", "despacho_a", "--stance", "literal", "--watchlists-mode", "auto"],
        home=home,
    ).returncode == 0
    assert _run_cli(
        [
            "profile",
            "init",
            "despacho_b",
            "--stance",
            "conservadora",
            "--watchlists-mode",
            "auto",
            "--no-activate",
        ],
        home=home,
    ).returncode == 0

    entries_a = [
        {
            "lista": "SAT_69B",
            "rfc": "AISL900101AA1",
            "nombre": "Cliente Aislado Despacho A SA de CV",
            "estatus": "definitivo",
            "oficio_dof": "500-05-2026-AISLADO",
            "fecha_dof": "2026-12-01",
            "aliases": [],
            "fund_ref": "cff:69-B",
        }
    ]
    entries_sha = hashlib.sha256(
        json.dumps(entries_a, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    snapshot_a = tmp_path / "corte_a.json"
    snapshot_a.write_text(
        json.dumps(
            {
                "schema_version": "glosador.watchlist_snapshot.v1",
                "version": "2026.12.06-despacho-a",
                "generated_at_cdmx": "2026-12-06T12:00:00-06:00",
                "sha256": entries_sha,
                "entries": entries_a,
                "jurisdicciones_riesgo": {},
            }
        ),
        encoding="utf-8",
    )

    synced = _run_cli(
        ["--profile", "despacho_a", "sync", "lists", "--source", str(snapshot_a)],
        home=home,
    )
    assert synced.returncode == 0
    synced_data = json.loads(synced.stdout)
    assert synced_data["profile"] == "despacho_a"
    assert "despacho_a" in synced_data["saved"]

    target = tmp_path / "target.json"
    target.write_text(
        json.dumps(
            {
                "id": "T-AISL",
                "fecha": "2026-12-05",
                "nombre": "Persona Distinta",
                "rfc": "AISL900101AA1",
            }
        ),
        encoding="utf-8",
    )

    # despacho_a ve su snapshot sincronizado (BLOCK, exit 2)
    hit_a = _run_cli(
        ["--profile", "despacho_a", "compliance", "check-screen", "--input", str(target)],
        home=home,
    )
    assert hit_a.returncode == 2
    assert json.loads(hit_a.stdout)["code"] == "SCREEN_BLOCK_HIT"

    # despacho_b tiene watchlists_mode='auto' sin corte sincronizado -> fail-closed exit 6
    unsynced_b = _run_cli(
        ["--profile", "despacho_b", "compliance", "check-screen", "--input", str(target)],
        home=home,
    )
    assert unsynced_b.returncode == 6
    assert json.loads(unsynced_b.stdout)["code"] == "SOURCE_UNVERIFIABLE"

    # Y pasando --watchlists demo explicitamente evalua sin ver el snapshot de despacho_a (exit 0)
    clean_b = _run_cli(
        ["--profile", "despacho_b", "compliance", "check-screen", "--input", str(target), "--watchlists", "demo"],
        home=home,
    )
    assert clean_b.returncode == 0
    assert json.loads(clean_b.stdout)["ok"] is True

    # Herencia de stance desde perfil activo (despacho_a = literal) y override CLI
    condo_file = tmp_path / "condo.json"
    condo_file.write_text(
        json.dumps(
            {
                "fecha": "2026-12-05",
                "valor_terreno_mxn": 1000000,
                "valor_construccion_habitacional_mxn": 4500000,
                "valor_construccion_comercial_mxn": 1500000,
                "monto_efectivo_mxn": 0,
                "es_condo_hotel": True,
            }
        ),
        encoding="utf-8",
    )
    inherited = _run_cli(
        ["--profile", "despacho_a", "compliance", "check-fiscal", "--input", str(condo_file)],
        home=home,
    )
    assert inherited.returncode == 2
    assert json.loads(inherited.stdout)["calc"]["iva_mxn"] == 240000.0

    overridden = _run_cli(
        [
            "--profile",
            "despacho_a",
            "compliance",
            "check-fiscal",
            "--input",
            str(condo_file),
            "--stance",
            "conservadora",
        ],
        home=home,
    )
    assert overridden.returncode == 2
    assert json.loads(overridden.stdout)["calc"]["iva_mxn"] == 960000.0


def test_doctor_codes_no_secret_leak_and_schema(tmp_path: Path) -> None:
    home = tmp_path / "glosador_home"
    secret_sentinel = "glosador_sk_SECRETO_TEST_NO_IMPRIMIR_999"

    doc_ok = _run_cli(
        ["doctor", "--fecha", "2026-12-05"],
        home=home,
        env_override={"GLOSADOR_API_KEY": secret_sentinel},
    )
    assert doc_ok.returncode == 0
    assert secret_sentinel not in doc_ok.stdout
    assert secret_sentinel not in doc_ok.stderr
    payload = json.loads(doc_ok.stdout)
    assert payload["ok"] is True
    assert payload["mode"] == "zero-config"
    assert payload["network_touched"] is False
    assert payload["cloud"]["api_key_configured"] is True
    assert payload["cloud"]["api_key_source"] == "env:GLOSADOR_API_KEY"
    assert payload["rulepack"]["corpus_verified"] == 21

    # Rulepack vencido -> exit 4
    doc_stale = _run_cli(["doctor", "--fecha", "2027-02-01"], home=home)
    assert doc_stale.returncode == 4
    assert json.loads(doc_stale.stdout)["code"] == "RULEPACK_STALE"

    # Corpus corrupto -> exit 6
    rp_copy = tmp_path / "rp_corrupto"
    shutil.copytree(
        ROOT / "src" / "lex_core" / "rulepacks" / "inmobiliario-mx" / "2026.12.01",
        rp_copy,
    )
    first_corpus = next((rp_copy / "corpus").rglob("*.json"))
    corrupted = json.loads(first_corpus.read_text(encoding="utf-8"))
    corrupted["txt"] += " ALTERADO"
    first_corpus.write_text(json.dumps(corrupted), encoding="utf-8")

    doc_corrupt = _run_cli(
        ["doctor", "--fecha", "2026-12-05", "--rulepack", str(rp_copy)],
        home=home,
    )
    assert doc_corrupt.returncode == 6
    assert json.loads(doc_corrupt.stdout)["code"] == "CORPUS_CORRUPT"

    # Schema discovery incluye nuevos comandos
    sch = _run_cli(["schema"], home=home)
    assert sch.returncode == 0
    cmds = json.loads(sch.stdout)["commands"]
    for expected in ("doctor", "profile init", "profile list", "profile show", "profile use"):
        assert expected in cmds


def test_profile_and_doctor_run_without_httpx_or_network(tmp_path: Path, monkeypatch) -> None:
    def _deny_socket(*args, **kwargs):
        raise RuntimeError("Red bloqueada: profile y doctor no deben abrir sockets")

    monkeypatch.setattr(socket, "socket", _deny_socket)
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "glosador_home"))
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_PROFILE", raising=False)
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "glosador_cli.mcp_client", raising=False)

    runner = CliRunner()
    assert runner.invoke(app, ["profile", "init", "local_only"]).exit_code == 0
    assert runner.invoke(app, ["profile", "list"]).exit_code == 0
    assert runner.invoke(app, ["profile", "show"]).exit_code == 0
    assert runner.invoke(app, ["profile", "use", "local_only"]).exit_code == 0
    assert runner.invoke(app, ["doctor", "--fecha", "2026-12-05"]).exit_code == 0

    assert "httpx" not in sys.modules
    assert "glosador_cli.mcp_client" not in sys.modules


def test_mcp_client_reads_custom_api_key_env(monkeypatch) -> None:
    monkeypatch.delenv("GLOSADOR_API_KEY", raising=False)
    monkeypatch.setenv("GLOSADOR_NO_DOTENV", "1")
    monkeypatch.delenv("GLOSADOR_KEY_CUSTOM", raising=False)

    with pytest.raises(AuthError, match="GLOSADOR_KEY_CUSTOM"):
        GlosadorMcpClient(api_key_env="GLOSADOR_KEY_CUSTOM")

    captured_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_auth.append(request.headers.get("Authorization", ""))
        body = json.loads(request.content.decode("utf-8"))
        method = body.get("method")
        if method == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"ok": True}})
        if method == "notifications/initialized":
            return httpx.Response(202, json={})
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"total": 0, "resultados": []}}},
        )

    monkeypatch.setenv("GLOSADOR_KEY_CUSTOM", "tok_custom_123")
    with GlosadorMcpClient(
        api_key_env="GLOSADOR_KEY_CUSTOM",
        transport=httpx.MockTransport(handler),
    ) as client:
        out = client.call_tool("ley_buscar", {"query": "LFPIORPI"})
    assert out == {"total": 0, "resultados": []}
    assert captured_auth and captured_auth[0] == "Bearer tok_custom_123"
