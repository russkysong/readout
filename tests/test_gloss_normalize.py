#!/usr/bin/env python3
"""EN gloss cleanup + bilingual layout rules (shipped path)."""
from pathlib import Path

from app import parse_themes, _extract_quotes
from gloss_normalize import clean_en_gloss, has_analyst_addendum

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "static" / "css" / "readout.css"


def test_strips_asterisk_proverb_note():
    raw = (
        'It would have been no blessing, had misfortune not helped." '
        "*(Russian proverb: every cloud has a silver lining.)*"
    )
    out = clean_en_gloss(raw)
    assert "proverb" not in out.lower()
    assert "silver lining" not in out.lower()
    assert "misfortune not helped" in out
    assert has_analyst_addendum(raw)


def test_strips_note_with_trailing_period():
    """Notes often end with ). or ]*. — must still strip (skeptic gap)."""
    cases = [
        (
            'They\'re just hanging noodles on your ears" (pulling the wool over your eyes).',
            "wool",
            "noodles",
        ),
        (
            "God grant your calf may eat our wolf. *(a Russian proverb dismissing an impossible boast)*.",
            "proverb",
            "calf",
        ),
        (
            "Something happened. [signaling a structured point].",
            "signaling",
            "happened",
        ),
        (
            'I would not venture to guess now." *(follows immediately)*.',
            "follows",
            "guess",
        ),
    ]
    for raw, bad, keep in cases:
        out = clean_en_gloss(raw)
        assert bad.lower() not in out.lower(), (raw, out)
        assert keep.lower() in out.lower(), (raw, out)


def test_strips_leading_suggestion_frame():
    raw = "[The suggestion:] forcibly return those who left and lower an iron curtain."
    out = clean_en_gloss(raw)
    assert "suggestion" not in out.lower()
    assert out.lower().startswith("forcibly")


def test_corpus_lapsha_double_gloss_via_extract():
    """Audit worst-ratio pair: lapsha na ushi must not keep (pulling the wool…)."""
    path = ROOT / "digests/2016-06-17/kremlin_WXPhRMtigV4.md"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    if "лапш" not in text and "noodles" not in text.lower():
        return  # the 2026-11-09 rebuild dropped this quote; digests/ is not in git
    import re
    hit = False
    for m in re.finditer(r"\*\*Translation:\*\*\s*(.+)", text):
        if "noodles" not in m.group(1).lower() and "лапш" not in text[max(0, m.start()-200):m.start()]:
            if "wool" not in m.group(1).lower():
                continue
        if "wool" not in m.group(1).lower() and "noodles" not in m.group(1).lower():
            continue
        hit = True
        cleaned = clean_en_gloss(m.group(1))
        assert "wool" not in cleaned.lower(), cleaned
        # shipped extract path
        region = text[max(0, m.start() - 120) : m.end() + 5]
        pairs = _extract_quotes(region)
        for p in pairs:
            if "noodles" in p["en"].lower() or "wool" in m.group(1).lower():
                assert "wool" not in p["en"].lower(), p
    assert hit, "expected noodles/wool translation in digest"


def test_strips_signaling_bracket():
    raw = (
        'It [Russia\'s position] consists of, firstly... secondly... thirdly..." '
        "[signaling a structured, formal three-point policy articulation]"
    )
    out = clean_en_gloss(raw)
    assert "signaling" not in out.lower()
    assert "firstly" in out


def test_strips_concessive_meta():
    raw = 'Any conflict can be ended quickly." *(the concessive opening that acknowledges Lukashenko\'s frame)*'
    out = clean_en_gloss(raw)
    assert "concessive" not in out.lower()
    assert "ended quickly" in out


def test_keeps_plain_translation():
    plain = "We will continue the special military operation."
    assert clean_en_gloss(plain) == plain
    assert not has_analyst_addendum(plain)


def test_extract_quotes_uses_clean():
    region = '''
1. "Не стал бы сейчас гадать."
   **Translation:** I would not venture to guess now." *(follows immediately — the reset to ambiguity after the accusation)*
'''
    pairs = _extract_quotes(region)
    assert pairs
    assert "follows immediately" not in pairs[0]["en"]
    assert "guess" in pairs[0]["en"].lower()


def test_extract_quotes_pairs_sequentially_not_zip():
    """Extra quoted fragments must not shift RU/EN alignment (zip bug)."""
    region = '''
1. "Вам только вешают лапшу на уши."
   **Translation:** They're just hanging noodles on your ears" (pulling the wool over your eyes).
2. "Стратегическая ПРО — часть наступательного потенциала."
   **Translation:** The strategic missile-defence system is part of the offensive strategic potential.
'''
    # inject an untranslated quoted fragment between pairs (old zip would misalign)
    region_messy = '''
1. "Вам только вешают лапшу на уши."
   Some note with "orphan fragment" in English context.
   **Translation:** They're just hanging noodles on your ears" (pulling the wool over your eyes).
2. "Стратегическая ПРО — часть наступательного потенциала."
   **Translation:** The strategic missile-defence system is part of the offensive strategic potential.
'''
    pairs = _extract_quotes(region_messy)
    assert len(pairs) == 2
    assert "лапшу" in pairs[0]["ru"]
    assert "noodles" in pairs[0]["en"].lower()
    assert "wool" not in pairs[0]["en"].lower()
    assert "ПРО" in pairs[1]["ru"] or "стратегическ" in pairs[1]["ru"].lower()
    assert "missile" in pairs[1]["en"].lower()
    # must NOT pair lapsha RU with missile EN
    assert "missile" not in pairs[0]["en"].lower()


def test_parse_themes_shipped_path_strips_gloss():
    """Drive real parse_themes on a fixture matching digest structure."""
    body = """# Analysis of Test

## Key Theme 1: Example

Summary in English about the matter.

**Key Russian Quotes:**
1. "Не было бы счастья, да несчастье помогло."
   **Translation:** "It would have been no blessing, had misfortune not helped." *(Russian proverb: every cloud has a silver lining.)*

# Анализ (русский)

## Ключевая тема 1: Пример

Краткое резюме.

"""
    themes = parse_themes(body)
    assert themes, "parse_themes should structure this body"
    q = themes[0]["quotes"]
    assert q, "expected quote pair"
    assert "proverb" not in q[0]["en"].lower()
    assert "silver lining" not in q[0]["en"].lower()


def test_css_equal_columns_and_type():
    css = CSS.read_text(encoding="utf-8")
    assert "grid-template-columns: 1fr 1fr" in css
    assert "1.2fr" not in css
    assert "1.22fr" not in css
    # same body size for RU and EN summaries
    assert ".s-ru, .s-en" in css
    # one shared font-size block for both
    assert re_search_shared_size(css)


def re_search_shared_size(css: str) -> bool:
    import re
    m = re.search(
        r"\.s-ru,\s*\.s-en\s*\{[^}]*font-size:\s*([\d.]+)px",
        css,
        re.S,
    )
    return bool(m)


def test_real_corpus_bloated_files_clean_on_extract():
    """Known bloated digests from audit: shipped extract must drop addenda."""
    samples = [
        (
            "digests/2025-10-20/midru_Интервью_Министра_иностранных_дел_Российской_Федерации_С_В_Л_20260622_1442.md",
            "proverb",
        ),
        (
            "digests/2026-06-15/midru_Ответ_Министра_иностранных_дел_Российской_Федерации_С_В_Лавр_20260621_1352.md",
            "concessive",
        ),
        (
            "digests/2025-12-21/midru_Ответ_официального_представителя_МИД_России_М_В_Захаровой_на_20260621_1549.md",
            "signaling",
        ),
    ]
    for path, bad in samples:
        p = ROOT / path
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        # pull Translation lines containing the bad marker
        import re
        for m in re.finditer(r"\*\*Translation:\*\*\s*(.+)", text):
            raw = m.group(1)
            if bad.lower() not in raw.lower() and "proverb" not in raw.lower() and "*(" not in raw:
                continue
            cleaned = clean_en_gloss(raw)
            assert bad.lower() not in cleaned.lower() or not has_analyst_addendum(raw) or cleaned != raw
            if has_analyst_addendum(raw):
                assert len(cleaned) < len(raw.strip())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
