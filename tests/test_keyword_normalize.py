#!/usr/bin/env python3
"""Tests for keyword canonicalize + match (shipped keyword_normalize path)."""
from pathlib import Path

from keyword_normalize import (
    bad_merge,
    canonicalize,
    expand_query,
    keyword_matches,
    normalize_keywords,
    reload_config,
)

ROOT = Path(__file__).resolve().parents[1]


def test_svo_family_merges():
    reload_config()
    for raw in ("SVO", "SMO", "special military operation", "Special Military Operation"):
        assert canonicalize(raw) == "special military operation", raw
    assert normalize_keywords(["SVO", "SMO", "special military operation", "NATO"]) == [
        "special military operation",
        "NATO",
    ]


def test_case_and_donbass():
    assert canonicalize("Donbas") == "Donbass"
    assert canonicalize("multipolarity") == "multipolarity"
    assert canonicalize("Multipolarity") == "multipolarity"
    assert canonicalize("global south") == "Global South"
    assert canonicalize("World Majority") == "World Majority"
    assert canonicalize("global majority") == "World Majority"


def test_denylist_and_junk():
    assert canonicalize("Foreign") is None
    assert canonicalize("Crisis") is None
    assert canonicalize("Framework") is None
    assert canonicalize("War") is None
    assert canonicalize("Rhetorical Framing of France as Destabilizer") is None
    assert canonicalize("Overarching Conceptual Frame") is None
    # compound tags must not die just because they contain a denylist word
    assert canonicalize("foreign policy") == "foreign policy"


def test_keep_ukraine_vs_kyiv_regime():
    assert canonicalize("Ukraine") == "Ukraine"
    assert canonicalize("Kyiv regime") == "Kyiv regime"
    assert canonicalize("Ukraine") != canonicalize("Kyiv regime")
    tags = normalize_keywords(["Ukraine", "Kyiv regime", "SVO"])
    assert "Ukraine" in tags
    assert "Kyiv regime" in tags
    assert "special military operation" in tags


def test_query_svo_matches_canonical_list():
    kws = ["special military operation", "NATO", "Lavrov"]
    assert keyword_matches("SVO", kws)
    assert keyword_matches("svo", kws)
    assert keyword_matches("SMO", kws)
    assert keyword_matches("special military operation", kws)
    assert not keyword_matches("Palestine", kws)
    # short alias must not false-hit unrelated tags (Svoboda contains "svo")
    assert not keyword_matches("SVO", ["Svoboda", "Ukraine"])


def test_expand_query_includes_aliases():
    forms = expand_query("SVO")
    assert "svo" in forms
    assert "special military operation" in forms


def test_bad_merge_geopolitics():
    assert bad_merge("Russia-US", "Russia-China")
    assert bad_merge("Palestine", "Israel")
    assert bad_merge("Nord Stream", "South Stream")
    assert bad_merge("denazification", "denuclearization")
    assert not bad_merge("special military operation", "special military operation")
    assert not bad_merge("sanctions", "Western sanctions")  # same cluster ok to merge


def test_eaeu_and_sanctions_family():
    assert canonicalize("Eurasian Economic Union") == "EAEU"
    assert canonicalize("Western sanctions") == "sanctions"
    assert canonicalize("EU sanctions") == "sanctions"


def test_aliases_file_exists():
    assert (ROOT / "keyword_aliases.json").is_file()
    assert (ROOT / "keyword_normalize.py").is_file()


if __name__ == "__main__":
    # run without pytest
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
