"""Pruebas de matriz juridica CFF (69/69-B/69-B Bis/49 Bis), listas internacionales e indice O(1)."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path

from lex_core.models import ScreenTarget
from lex_core.rulepack import load_rulepack
from lex_core.screening import WatchlistSearchIndex, screen_target


def _snap(entries: list[dict]) -> dict:
    return {"jurisdicciones_riesgo": {}, "entries": entries}


def test_cff_69b_and_69b_bis_desvirtuado_and_sentencia_favorable_never_block() -> None:
    rp = load_rulepack()
    wl = _snap(
        [
            {
                "lista": "SAT_69B",
                "estatus": "desvirtuado",
                "rfc": "DESV900101AA1",
                "nombre": "Proveedora Materialidad Acreditada SA de CV",
                "oficio_dof": "500-05-2026-DESV",
                "fund_ref": "cff:69-B",
            },
            {
                "lista": "SAT_69B_BIS",
                "estatus": "sentencia_favorable",
                "rfc": "SFAB910202BB2",
                "nombre": "Escision Nulidad Firme SAPI de CV",
                "oficio_dof": "500-05-2026-SFAB",
                "fund_ref": "cff:69-B_Bis",
            },
            {
                "lista": "SAT_69_CONDONADOS",
                "estatus": "condonado",
                "rfc": "COND920303CC3",
                "nombre": "Contribuyente Condonado SA",
                "oficio_dof": "SAT-69-COND-1",
                "fund_ref": "cff:69_condonados",
            },
        ]
    )

    d_desv = screen_target(
        ScreenTarget(nombre="Proveedora Materialidad Acreditada", rfc="DESV900101AA1"),
        wl,
        rp,
        fecha=date(2026, 12, 14),
    )
    assert d_desv.ok is True
    assert d_desv.sev == "INFO"
    assert d_desv.code == "SCREEN_HISTORY_CLEARED"
    assert d_desv.calc["matches"][0]["oficio_dof"] == "500-05-2026-DESV"

    d_sf = screen_target(
        ScreenTarget(nombre="Escision Nulidad Firme SAPI", rfc="SFAB910202BB2"),
        wl,
        rp,
        fecha=date(2026, 12, 14),
    )
    assert d_sf.ok is True
    assert d_sf.sev == "INFO"
    assert d_sf.code == "SCREEN_HISTORY_CLEARED"

    d_cond = screen_target(
        ScreenTarget(nombre="Contribuyente Condonado SA", rfc="COND920303CC3"),
        wl,
        rp,
        fecha=date(2026, 12, 14),
    )
    assert d_cond.ok is True
    assert d_cond.sev == "INFO"


def test_cff_blocks_vs_presunto_warns_and_international_lists() -> None:
    rp = load_rulepack()
    wl = _snap(
        [
            {
                "lista": "SAT_69B_BIS",
                "estatus": "definitivo",
                "rfc": "PERD880101ZZ1",
                "nombre": "Transmisora Perdidas Indebidas SA",
                "oficio_dof": "500-05-BIS-DEF",
                "fund_ref": "cff:69-B_Bis",
            },
            {
                "lista": "SAT_69B",
                "estatus": "presunto",
                "rfc": "PRES880101ZZ2",
                "nombre": "Presunta En Desvirtuacion SA",
                "oficio_dof": "500-05-PRES",
                "fund_ref": "cff:69-B",
            },
            {
                "lista": "SAT_69_SENTENCIAS",
                "estatus": "sentencia_firme",
                "rfc": "SENT880101ZZ3",
                "nombre": "Sentenciada Fiscal SA",
                "oficio_dof": "SAT-69-SENT",
                "fund_ref": "cff:69_sentencias",
            },
            {
                "lista": "UE_FSF",
                "estatus": "eu_sanctioned",
                "rfc": "",
                "nombre": "Euro Sanctions Target GmbH",
                "oficio_dof": "EU-2026-001",
                "fund_ref": "lfpiorpi:18",
            },
            {
                "lista": "UK_OFSI",
                "estatus": "asset_freeze",
                "rfc": "",
                "nombre": "Thames Designated Holdings Ltd",
                "oficio_dof": "UK-OFS-002",
                "fund_ref": "lfpiorpi:18",
            },
            {
                "lista": "OFAC_CONS",
                "estatus": "ssi_non_sdn",
                "rfc": "",
                "nombre": "Sectoral Sanctioned Corp",
                "oficio_dof": "OFAC-CONS-01",
                "fund_ref": "lfpiorpi:18",
            },
            {
                "lista": "US_CSL",
                "estatus": "bis_entity_list",
                "rfc": "",
                "nombre": "BIS Denied Exports Inc",
                "oficio_dof": "US-CSL-01",
                "fund_ref": "lfpiorpi:18",
            },
            {
                "lista": "BID_SANCIONADOS",
                "estatus": "debarred",
                "rfc": "",
                "nombre": "Constructora Sancionada BID SA",
                "oficio_dof": "BID-2026-01",
                "fund_ref": "lfpiorpi:18",
            },
        ]
    )

    assert screen_target(ScreenTarget(nombre="X", rfc="PERD880101ZZ1"), wl, rp).sev == "BLOCK"
    d_pres = screen_target(ScreenTarget(nombre="X", rfc="PRES880101ZZ2"), wl, rp)
    assert d_pres.sev == "WARN" and d_pres.ok is False
    assert screen_target(ScreenTarget(nombre="X", rfc="SENT880101ZZ3"), wl, rp).sev == "BLOCK"
    assert screen_target(ScreenTarget(nombre="Euro Sanctions Target GmbH"), wl, rp).sev == "BLOCK"
    assert screen_target(ScreenTarget(nombre="Thames Designated Holdings Ltd"), wl, rp).sev == "BLOCK"
    assert screen_target(ScreenTarget(nombre="Sectoral Sanctioned Corp"), wl, rp).sev == "BLOCK"
    assert screen_target(ScreenTarget(nombre="BIS Denied Exports Inc"), wl, rp).sev == "BLOCK"
    assert screen_target(ScreenTarget(nombre="Constructora Sancionada BID"), wl, rp).sev == "BLOCK"


def test_watchlist_search_index_fast_lookup_k_anon_and_local_lpb(tmp_path: Path) -> None:
    rp = load_rulepack()
    entries = [
        {
            "lista": "SAT_69B",
            "estatus": "definitivo",
            "rfc": f"RAND{i:06d}XX1",
            "nombre": f"Empresa Sintetica Numero {i} SA de CV",
            "aliases": [],
            "oficio_dof": f"OF-{i}",
            "fund_ref": "cff:69-B",
        }
        for i in range(1500)
    ]
    entries.append(
        {
            "lista": "OFAC_SLS",
            "estatus": "sdn_blocked",
            "rfc": "AGU990101777",
            "nombre": "Consorcio Aguila Dorada Internacional",
            "aliases": ["Aguila Dorada Group"],
            "oficio_dof": "OFAC-999",
            "fund_ref": "lfpiorpi:18",
        }
    )
    wl = _snap(entries)
    index = WatchlistSearchIndex(entries)

    t0 = time.perf_counter()
    res = screen_target(
        ScreenTarget(nombre="Consorcio Aguila Dorada Intl"),
        wl,
        rp,
        search_index=index,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res.sev == "BLOCK" or res.sev == "WARN"
    assert res.calc["matches"][0]["lista"] == "OFAC_SLS"
    assert elapsed_ms < 250.0

    # k-anonymity prefix5 lookup
    digest = hashlib.sha256(b"AGU990101777").hexdigest()
    bucket = index.lookup_rfc_k_anon(digest[:5])
    assert any(item["rfc_sha256"] == digest and item["lista"] == "OFAC_SLS" for item in bucket)

    # Local reserved file (e.g. client UIF LPB) adds only SHA-256 provenance, never leaks PII
    local_lpb = tmp_path / "uif_lpb_local.json"
    local_bytes = json.dumps(
        {
            "entries": [
                {
                    "lista": "UIF_LPB",
                    "estatus": "bloqueada_uif",
                    "rfc": "LPB010101AAA",
                    "nombre": "Persona Reservada Local",
                    "oficio_dof": "UIF-RESERVADO",
                    "fund_ref": "lfpiorpi:18",
                }
            ]
        }
    ).encode("utf-8")
    local_lpb.write_bytes(local_bytes)

    d_lpb = screen_target(
        ScreenTarget(nombre="Otra Razon", rfc="LPB010101AAA"),
        wl,
        rp,
        search_index=index,
        local_watchlists_paths=[local_lpb],
    )
    assert d_lpb.sev == "BLOCK"
    assert d_lpb.calc["local_watchlists_sha256"][0]["sha256"] == hashlib.sha256(local_bytes).hexdigest()
