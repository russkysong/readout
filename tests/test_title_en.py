#!/usr/bin/env python3
"""EN list titles for the sidebar RU/EN toggle must be Latin when digests have EN themes."""
from app import _extract_title_en, _mostly_latin


def test_analysis_english_uses_first_theme():
    body = """# Analysis (English)

## Theme 1: Primakov's Legacy and Foresight of Multipolarity

Some summary.

# Анализ (русский)
"""
    en = _extract_title_en({}, body)
    assert "Primakov" in en
    assert _mostly_latin(en)


def test_analysis_of_russian_uses_key_theme():
    body = """# Analysis of Совещание с членами Правительства

## Key Theme 1: Winter Energy and Heating Infrastructure

Text.
"""
    en = _extract_title_en({}, body)
    assert "Winter Energy" in en
    assert _mostly_latin(en)


def test_prefers_frontmatter():
    en = _extract_title_en({"title_en": "Joint press conference"}, "# Analysis (English)\n")
    assert en == "Joint press conference"


def test_rejects_cyrillic_only_h1():
    body = "# Analysis of Пленарное заседание\n\n## Ключевая тема 1: Что-то\n"
    # no English theme
    en = _extract_title_en({}, body)
    assert en == ""


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
