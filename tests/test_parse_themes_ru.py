#!/usr/bin/env python3
"""RU summaries that open with «…» must still populate summary_ru (not eaten as quotes)."""
from app import parse_themes, _split_theme_body


def test_ru_summary_starting_with_guillemet():
    body = """# Analysis of Test

## Key Theme 1: Example

English summary about the missile.

**Key Russian Quotes:**
1. "Орешник — ракета."
   **Translation:** Oreshnik is a missile.

# Анализ (русский)

## Ключевая тема 1: Пример

«Орешник» — это баллистическая ракета средней дальности. Её испытание было автоматическим.

**Ключевые цитаты:**
1. «Орешник — ракета.»
"""
    themes = parse_themes(body)
    assert themes and len(themes) == 1
    assert themes[0]["summary_en"]
    assert "Орешник" in themes[0]["summary_ru"]
    assert "баллистическая" in themes[0]["summary_ru"]


def test_numbered_quote_still_splits():
    """Numbered «quote» lines remain quote region, not summary."""
    block = '''Краткий текст резюме.

1. «Полная цитата оратора здесь.»
'''
    summary, _, qregion = _split_theme_body(block)
    assert "Краткий текст" in summary
    assert "Полная цитата" in qregion


def test_corpus_oreshnik_if_present():
    from pathlib import Path
    from app import _parse_fm, parse_themes
    p = Path("digests/2024-12-06/mfa_2vQsgl9Rmac.md")
    if not p.is_file():
        return
    th = parse_themes(_parse_fm(p.read_text(encoding="utf-8"))[1])
    t10 = next((t for t in th if t["n"] == 10), None)
    if not t10:
        return
    # was empty before fix when RU opened with «Орешник»
    assert t10["summary_ru"].strip(), "theme 10 RU summary should not be empty"


if __name__ == "__main__":
    test_ru_summary_starting_with_guillemet()
    test_numbered_quote_still_splits()
    test_corpus_oreshnik_if_present()
    print("PASS")
