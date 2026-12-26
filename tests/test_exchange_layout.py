#!/usr/bin/env python3
"""Key exchange layout: no empty RU cell when only EN has Q/A."""
import re
from pathlib import Path
from app import app, parse_themes, _parse_exchange_turns, _rel_from_public_id, digest_public_id


def test_parse_exchange_turns():
    turns = _parse_exchange_turns(
        "Q: A journalist asked about Skolkovo.\n"
        "A: Medvedev said it is crucial but not the only link."
    )
    assert len(turns) == 2
    assert turns[0]["role"] == "Q"
    assert "Skolkovo" in turns[0]["text"]
    assert turns[1]["role"] == "A"
    ru = _parse_exchange_turns("**В:** Вопрос?\n**О:** Ответ.")
    # after clean ** is stripped; raw still works via optional **
    assert ru[0]["role"] == "Q"
    assert ru[1]["role"] == "A"


_EN_ONLY_EXCHANGE_BODY = """# Analysis of Press conference

## Key Theme 1: Modernization and Innovation (Skolkovo)

Medvedev described Skolkovo as one link in modernization.

**Key Exchange:**
**Q:** A journalist asked about Skolkovo.
**A:** Medvedev said it is crucial but not the only link.

**Key Russian Quotes:**
1. "Сколково — важное, но не единственное звено модернизации."
   **Translation:** Skolkovo is an important but not the only link of modernization.

# Анализ (русский)

## Тема 1: Модернизация и Сколково

Медведев назвал Сколково одним из звеньев модернизации.
"""


# The corpus digest 2011-05-20/kremlin_ILhTIjp9xS4.md lost its Key Exchange in the
# 2026-11-09 EN rebuild, and digests/ is not in git, so the EN-only exchange layout is
# covered by the inline fixture tests below instead of a mutable corpus file.


def test_inline_fixture_en_only_mode_skolkovo():
    themes = parse_themes(_EN_ONLY_EXCHANGE_BODY)
    assert themes
    t0 = themes[0]
    assert t0["exchange_mode"] == "en_only"
    assert t0["exchange_turns_en"]
    assert t0["exchange_turns_en"][0]["role"] == "Q"
    assert not t0["exchange_turns_ru"]


def test_inline_fixture_content_html_script_quote_beside_exchange():
    from flask import render_template
    with app.test_request_context():
        html = render_template(
            "content.html", fm={}, html="", themes=parse_themes(_EN_ONLY_EXCHANGE_BODY),
            sections=None, keywords=[], id=None, has_transcript=False,
        )
    # EN-only + quotes → script column + EN exchange (not empty RU, not solo)
    assert "x-script" in html
    assert "Из стенограммы" in html
    assert "Key exchange" in html
    assert "Skolkovo" in html or "модернизац" in html
    # Russian script line present next to exchange
    assert "xq-ru" in html
    assert "модернизац" in html or "Сколково" in html
    assert "Сколково" in html


def test_unaligned_corpus_digest_renders_language_sections():
    """digests/2011-05-20/kremlin_ILhTIjp9xS4.md: EN 33 / RU 36 themes that diverge from theme 11; never juxtapose by number."""
    rel = "2011-05-20/kremlin_ILhTIjp9xS4.md"
    if not Path("digests", rel).is_file():
        return
    body = Path("digests", rel).read_text(encoding="utf-8")
    html = app.test_client().get("/content/" + rel).data.decode()
    assert "lang-notice" not in html
    assert "Veterans" in html
    # RU headings are "## Тема N:" or "## Ключевая тема N:" (local regen, 2026-11-26).
    if body.count("## Key Theme") == len(re.findall(r"^## (?:Ключевая тема|Тема) \d+", body, re.M)):
        # The 2026-11-09 repair aligned EN and RU themes, so side-by-side is correct.
        assert "theme-grid" in html
        return
    assert 'id="lang-ru-h"' in html and 'id="lang-en-h"' in html
    assert "theme-grid" not in html
    assert "Членство России в Европейском суде" in html


def test_both_mode_renders_parallel():
    """Find any digest with both exchanges; if none, skip structure check via synthetic."""
    from app import parse_themes as pt
    # synthetic body
    body = """
## Key Theme 1: Test

EN summary.

**Key Exchange:**
**Q:** English question?
**A:** English answer.

**Key Russian Quotes:**
1. "тест"
   **Translation:** test

# Анализ (русский)

## Ключевая тема 1: Тест

Русское резюме.

**Ключевой обмен:**
**В:** Русский вопрос?
**О:** Русский ответ.
"""
    themes = pt(body)
    assert themes[0]["exchange_mode"] == "both"
    assert themes[0]["exchange_turns_ru"][0]["role"] == "Q"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
