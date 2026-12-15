"""Libreria pura determinista de compliance inmobiliario (sin red ni PII)."""

from lex_core.beneficial_owner import check_bc
from lex_core.compliance import check_fiscal, check_tx
from lex_core.crm_audit import evaluate_crm_batch
from lex_core.models import (
    BcEdge,
    BcInput,
    BcNode,
    CorpusEntry,
    Dictamen,
    FiscalInput,
    Fundamento,
    InterpretiveFork,
    Nom247Input,
    PrivacidadInput,
    Rulepack,
    ScreenTarget,
    TxInput,
    TxPrevio,
    WatchlistMatch,
)
from lex_core.nom247_privacidad import check_nom247, check_privacidad
from lex_core.rulepack import (
    RulepackStaleError,
    assert_vigente,
    list_corpus_refs,
    load_corpus_entry,
    load_rulepack,
    load_watchlist_bundle,
    verify_rulepack_bundle,
)
from lex_core.screening import (
    WatchlistSearchIndex,
    classify_match_severity,
    extract_targets_from_crm,
    normalize_rfc,
    screen_target,
)

__all__ = [
    "BcEdge",
    "BcInput",
    "BcNode",
    "CorpusEntry",
    "Dictamen",
    "FiscalInput",
    "Fundamento",
    "InterpretiveFork",
    "Nom247Input",
    "PrivacidadInput",
    "Rulepack",
    "RulepackStaleError",
    "ScreenTarget",
    "TxInput",
    "TxPrevio",
    "WatchlistMatch",
    "WatchlistSearchIndex",
    "assert_vigente",
    "check_bc",
    "check_fiscal",
    "check_nom247",
    "check_privacidad",
    "check_tx",
    "classify_match_severity",
    "evaluate_crm_batch",
    "extract_targets_from_crm",
    "list_corpus_refs",
    "load_corpus_entry",
    "load_rulepack",
    "load_watchlist_bundle",
    "normalize_rfc",
    "screen_target",
    "verify_rulepack_bundle",
]
