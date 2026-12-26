"""Tests for build_keyword_map theme splitting and index shape."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "devtools"))
from build_keyword_map import _split_themes  # noqa: E402


def test_split_themes_extracts_keywords():
    body = """
# Analysis

## Key Theme 1: Bilateral Opening

**Keywords:** Bangladesh, bilateral relations, Lavrov

Some summary.

## Key Theme 2: Sanctions And The West

**Keywords:** sanctions, Ukraine, collective West

More text.
"""
    themes = _split_themes(body)
    assert len(themes) >= 2
    assert themes[0]["n"] == 1
    assert "Bilateral" in themes[0]["title"] or "bilateral" in themes[0]["title"].lower()
    kws0 = [k.lower() for k in themes[0]["keywords"]]
    assert any("bangladesh" in k for k in kws0)
    kws1 = [k.lower() for k in themes[1]["keywords"]]
    assert any("sanction" in k for k in kws1)


def test_split_themes_empty_without_heads():
    assert _split_themes("No themes here, just prose.") == []
