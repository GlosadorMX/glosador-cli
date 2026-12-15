"""Pruebas del MVP Real Estate CLI Compliance for CRM (rulepacks por usuario, adaptadores CRM, loopback HTTP)."""

from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from typer.testing import CliRunner

from glosador_cli.app import app
from glosador_cli.profiles import compute_user_rulepack_sha256
from lex_core.crm_adapters import normalize_crm_payload
from lex_core.crm_audit import evaluate_crm_batch
from lex_core.crm_server import create_crm_http_server
from lex_core.rulepack import get_bundle_dir, load_rulepack, load_watchlist_bundle, verify_rulepack_bundle

ROOT = Path(__file__).resolve().parents[1]


def test_profile_import_valid_sha_mismatch_and_invalid_threshold(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "home"))
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    runner = CliRunner()

    rp_payload = {
        "schema_version": "glosador.user_rulepack.v1",
        "slug": "desarrollo_cdmx",
        "display_name": "Torre Reforma Preventas",
        "vertical": "inmobiliario-mx",
        "rulepack_version": "2026.12.01",
        "stance": "conservadora",
        "entity_role": "desarrollador",
        "entidad_federativa": "CDMX",
        "crm_source": "hubspot",
        "screening_threshold": 0.80,
        "internal_alert_pct": 80,
        "watchlists_mode": "demo",
        "checks_enabled": ["pld_tx", "fiscal", "screening", "bc", "nom247", "privacidad"],
        "mcp_url": "https://mcp.glosador.com.mx/mcp",
        "api_key_env": "GLOSADOR_API_KEY",
    }
    rp_payload["sha256"] = compute_user_rulepack_sha256(rp_payload)
    good_file = tmp_path / "good.rulepack.json"
    good_file.write_text(json.dumps(rp_payload), encoding="utf-8")

    res = runner.invoke(app, ["profile", "import", str(good_file)])
    assert res.exit_code == 0, res.stdout
    out = json.loads(res.stdout)
    assert out["ok"] is True
    assert out["profile"] == "desarrollo_cdmx"
    assert out["crm_source"] == "hubspot"
    assert out["internal_alert_pct"] == 80
    assert "httpx" not in sys.modules

    # SHA-256 alterado -> exit 6
    tampered = dict(rp_payload)
    tampered["internal_alert_pct"] = 90
    bad_sha_file = tmp_path / "tampered.rulepack.json"
    bad_sha_file.write_text(json.dumps(tampered), encoding="utf-8")
    res_sha = runner.invoke(app, ["profile", "import", str(bad_sha_file), "--overwrite"])
    assert res_sha.exit_code == 6
    assert json.loads(res_sha.stdout)["code"] == "SOURCE_UNVERIFIABLE"

    # internal_alert_pct > 100 -> exit 3 (nunca permite relajar umbral legal)
    relaxed = dict(rp_payload)
    relaxed["internal_alert_pct"] = 120
    relaxed["sha256"] = compute_user_rulepack_sha256(relaxed)
    bad_range_file = tmp_path / "relaxed.rulepack.json"
    bad_range_file.write_text(json.dumps(relaxed), encoding="utf-8")
    res_range = runner.invoke(app, ["profile", "import", str(bad_range_file), "--overwrite"])
    assert res_range.exit_code == 3


def test_crm_adapters_normalize_all_formats() -> None:
    hs, f_hs = normalize_crm_payload(
        {
            "results": [
                {
                    "id": "HS-1",
                    "properties": {
                        "contact_name": "Ana Perez",
                        "rfc": "PEAA800101XX1",
                        "closedate": "2026-12-05T14:22:00Z",
                        "amount": "500000",
                        "payment_method": "wire",
                    },
                }
            ]
        },
        crm_format="auto",
    )
    assert f_hs == "hubspot"
    assert hs["clientes"][0]["tx_input"]["medio_pago"] == "transferencia"
    assert hs["clientes"][0]["tx_input"]["fecha"] == "2026-12-05"

    sf, f_sf = normalize_crm_payload(
        {
            "records": [
                {
                    "Id": "006SF1",
                    "Account": {"Name": "Inmobiliaria X", "RFC__c": "INX200101XX2"},
                    "CloseDate": "2026-12-05",
                    "Amount": 970000,
                    "Payment_Method__c": "cash",
                }
            ]
        },
        crm_format="auto",
    )
    assert f_sf == "salesforce"
    assert sf["clientes"][0]["tx_input"]["medio_pago"] == "efectivo"

    pd, f_pd = normalize_crm_payload(
        {
            "data": [
                {
                    "id": 42,
                    "person_name": "Carlos Ruiz",
                    "add_time": "2026-12-05 09:00:00",
                    "value": 300000,
                    "payment_method": "check",
                }
            ]
        },
        crm_format="auto",
    )
    assert f_pd == "pipedrive"
    assert pd["clientes"][0]["tx_input"]["medio_pago"] == "cheque"

    csv_text = "id,nombre,rfc,fecha,monto_mxn,medio_pago\nC1,Luis Vega,VEGL850101XX1,2026-12-05,400000,spei\n"
    cv, f_cv = normalize_crm_payload(csv_text, crm_format="auto")
    assert f_cv == "csv"
    assert cv["clientes"][0]["id"] == "C1"
    assert cv["clientes"][0]["tx_input"]["medio_pago"] == "transferencia"

    flat, f_fl = normalize_crm_payload(
        {"id": "F-1", "nombre": "Sofia Sol", "fecha": "2026-12-05", "monto_mxn": 150000, "medio_pago": "card"},
        crm_format="auto",
    )
    assert f_fl == "flat-json"
    assert flat["clientes"][0]["tx_input"]["medio_pago"] == "tarjeta"


def test_check_crm_nom247_privacidad_early_alert_and_zero_pii_crm_patch(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GLOSADOR_HOME", str(tmp_path / "home"))
    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    runner = CliRunner()

    rp_payload = {
        "schema_version": "glosador.user_rulepack.v1",
        "slug": "preventa_80",
        "display_name": "Alerta 80% Preventa",
        "stance": "conservadora",
        "entity_role": "desarrollador",
        "crm_source": "hubspot",
        "watchlists_mode": "demo",
        "internal_alert_pct": 80,
        "checks_enabled": ["pld_tx", "fiscal", "screening", "bc", "nom247", "privacidad"],
    }
    rp_file = tmp_path / "p80.rulepack.json"
    rp_file.write_text(json.dumps(rp_payload), encoding="utf-8")
    assert runner.invoke(app, ["profile", "import", str(rp_file)]).exit_code == 0

    crm_batch = {
        "clientes": [
            {
                "id": "LEAD-80",
                "nombre_rimbombante": "Cliente Confidencial Uno",
                "rfc_ficticio": "CCU880101ZZ9",
                "tx_input": {
                    "fecha": "2026-12-05",
                    "monto_mxn": 780000.00,
                    "medio_pago": "transferencia",
                    "tipo_actividad": "compraventa_desarrollo",
                },
                "nom247_input": {
                    "fecha": "2026-12-05",
                    "inmueble_ref": "DEPTO-14B",
                    "precio_total_mxn": 3200000,
                    "m2_construccion": 110,
                    "es_preventa": True,
                    "folio_rpca": "",
                },
                "privacidad_input": {
                    "fecha": "2026-12-05",
                    "aviso_privacidad_previo": False,
                    "recaba_datos_patrimoniales_kyc": True,
                    "consentimiento_expreso_patrimonial": False,
                },
            }
        ]
    }
    crm_file = tmp_path / "crm.json"
    crm_file.write_text(json.dumps(crm_batch), encoding="utf-8")

    res = runner.invoke(app, ["compliance", "check-crm", "--input", str(crm_file)])
    assert res.exit_code == 2
    assert "httpx" not in sys.modules
    data = json.loads(res.stdout)
    assert data["profile"] == "preventa_80"
    item = data["items"][0]
    codes = item["compliance_channel"]["codes"]
    assert "PLD_ALERTA_PREVENTIVA_INTERNA" in codes
    assert "NOM247_BLOQUEO_PUBLICACION" in codes
    assert "PRIVACIDAD_BLOQUEO_CONSENTIMIENTO" in codes

    # Invariante 0 PII / 0 tip-off en crm_patch (Art. 38 LFPIORPI)
    patch_str = json.dumps(item["crm_patch"])
    assert item["crm_patch"]["glosador_gate_status"] == "BLOCKED"
    assert item["crm_patch"]["glosador_audit_id"].startswith("aud_")
    for forbidden in ("Cliente Confidencial Uno", "CCU880101ZZ9", "SAT_", "OFAC", "PDN", "EFOS", "NOM247", "PRIVACIDAD"):
        assert forbidden not in patch_str


def test_crm_serve_loopback_health_evaluate_and_rejects_public_bind() -> None:
    runner = CliRunner()
    bad_host = runner.invoke(app, ["compliance", "crm-serve", "--host", "0.0.0.0", "--port", "8765"])
    assert bad_host.exit_code == 3
    assert "loopback" in bad_host.stdout.lower()

    bundle_dir = get_bundle_dir(None)
    rp = load_rulepack(bundle_dir)
    rp_meta = verify_rulepack_bundle(bundle_dir)
    wl = load_watchlist_bundle(bundle_dir)

    server = create_crm_http_server(
        host="127.0.0.1",
        port=0,
        rp=rp,
        watchlists=wl,
        stance="conservadora",
        profile_name="mvp_despacho",
        rulepack_meta=rp_meta,
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=5) as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
        assert health["ok"] is True
        assert health["loopback_only"] is True
        assert health["profile"] == "mvp_despacho"
        assert health["rulepack_version"] == rp.version

        # POST HubSpot JSON en mode=crm_only (cero compliance_channel / cero nombres)
        hs_body = (ROOT / "examples/crm_hubspot_deal.json").read_bytes()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/crm/evaluate?crm_format=hubspot&mode=crm_only",
            data=hs_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            res_hs = json.loads(resp.read().decode("utf-8"))
        assert res_hs["crm_format"] == "hubspot"
        assert res_hs["total"] == 2
        assert res_hs["blocked"] >= 1
        for it in res_hs["items"]:
            assert "compliance_channel" not in it
            assert "nombre" not in it
            assert "crm_patch" in it

        # POST CSV directo
        csv_body = (ROOT / "examples/crm_leads_inmobiliarios.csv").read_bytes()
        req_csv = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/crm/evaluate",
            data=csv_body,
            headers={"Content-Type": "text/csv; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req_csv, timeout=5) as resp:
            assert resp.status == 200
            res_csv = json.loads(resp.read().decode("utf-8"))
        assert res_csv["crm_format"] == "csv"
        assert res_csv["total"] == 2
        assert res_csv["blocked"] == 1
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)


def test_custom_xgcc_webhook_auth_private_bind_and_outbound_legal_hmac() -> None:
    runner = CliRunner()
    # --allow-private-bind sin --webhook-token debe fallar (exit 3)
    no_tok = runner.invoke(
        app,
        ["compliance", "crm-serve", "--host", "0.0.0.0", "--port", "8765", "--allow-private-bind"],
    )
    assert no_tok.exit_code == 3
    assert "webhook-token" in no_tok.stdout.lower()

    # Receptor local del canal reservado de Legal (verifica firma HMAC-SHA256)
    received_alerts: list[tuple[dict[str, str], bytes]] = []

    class _LegalReceiver(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(n)
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            received_alerts.append((hdrs, raw))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"received":true}')

    legal_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LegalReceiver)
    legal_port = legal_srv.server_address[1]
    legal_thread = threading.Thread(target=legal_srv.serve_forever, daemon=True)
    legal_thread.start()

    bundle_dir = get_bundle_dir(None)
    rp = load_rulepack(bundle_dir)
    rp_meta = verify_rulepack_bundle(bundle_dir)
    wl = load_watchlist_bundle(bundle_dir)

    server = create_crm_http_server(
        host="127.0.0.1",
        port=0,
        rp=rp,
        watchlists=wl,
        stance="conservadora",
        profile_name="xgcc_piloto",
        rulepack_meta=rp_meta,
        webhook_token="xgcc_tok_secret_99",
        legal_webhook_url=f"http://127.0.0.1:{legal_port}/alerts",
        legal_webhook_secret="hmac_legal_key_77",
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        xgcc_raw = json.loads((ROOT / "examples/xgcc_apartado_webhook.json").read_text(encoding="utf-8"))
        # Omitir fecha para probar default CDMX automático en payloads de apartado
        xgcc_raw.pop("fecha", None)
        body = json.dumps(xgcc_raw).encode("utf-8")

        # 1) Sin token -> 401
        req_unauth = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/crm/evaluate?crm_format=custom&mode=crm_only",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_unauth, timeout=5)
        assert exc_info.value.code == 401

        # 2) Con Bearer token en mode=crm_only -> 200 al CRM (0 PII / 0 tip-off) + alerta firmada a Legal
        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/crm/evaluate?crm_format=custom&mode=crm_only",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer xgcc_tok_secret_99",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            assert resp.status == 200
            crm_res = json.loads(resp.read().decode("utf-8"))

        assert crm_res["crm_format"] == "custom"
        assert crm_res["total"] == 1
        assert crm_res["crm_patch"]["external_id"] == "TM-402"
        assert crm_res["crm_patch"]["glosador_gate_status"] in ("BLOCKED", "REVIEW")
        assert crm_res["legal_alerts_sent"] == 1
        crm_dump = json.dumps(crm_res)
        for forbidden in ("Constructora Altiplano", "CAD210510XX9", "NOM247", "PRIVACIDAD", "SAT_", "OFAC", "SCREEN_"):
            assert forbidden not in crm_dump

        # 3) Verificar payload recibido por Legal + firma HMAC-SHA256 válida + glosador_links
        assert len(received_alerts) == 1
        hdrs, alert_bytes = received_alerts[0]
        expected_sig = "sha256=" + hmac.new(
            b"hmac_legal_key_77", alert_bytes, hashlib.sha256
        ).hexdigest()
        assert hdrs.get("x-glosador-signature-256") == expected_sig
        alert_json = json.loads(alert_bytes.decode("utf-8"))
        assert alert_json["schema_version"] == "glosador.compliance_alert.v1"
        assert alert_json["external_id"] == "TM-402"
        ch = alert_json["compliance_channel"]
        assert "SCREEN_REVIEW_HIT" in ch["codes"]
        assert "NOM247_INCOMPLETO" in ch["codes"]
        assert len(ch["matches"]) >= 1
        assert len(ch["glosador_links"]) >= 1
        assert all(link["url"].startswith("https://glosador.com.mx") for link in ch["glosador_links"])
        assert len(ch["actions"]) >= 1
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)
        legal_srv.shutdown()
        legal_srv.server_close()
        legal_thread.join(timeout=2)
