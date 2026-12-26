#!/usr/bin/env python3
"""Famous quote detection + UI highlight wiring."""
from famous_quotes import match_famous, tag_quotes, scan_body_famous
from app import app, parse_themes
from pathlib import Path


def test_match_famous_catalog():
    hit = match_famous("кто не с нами, тот против нас — это что, диалог?")
    assert hit and hit["id"] == "kto_ne_s_nami"
    hit2 = match_famous("Победа будет за нами.")
    assert hit2 and hit2["id"] == "pobeda_za_nami"
    assert match_famous("обычный длинный дипломатический оборот о сотрудничестве и партнёрстве без лозунгов") is None


def test_tag_quotes():
    qs = tag_quotes([
        {"ru": "Победа будет за нами.", "en": "Victory will be ours."},
        {"ru": "Обычная цитата о товарообороте в 20 млрд.", "en": "Trade of $20bn."},
    ])
    assert qs[0]["famous"] is True
    assert qs[0]["famous_label"]
    assert qs[1]["famous"] is False


def test_parse_themes_tags_famous():
    body = """
## Key Theme 1: Test

Summary.

**Key Russian Quotes:**
1. "Победа будет за нами."
   **Translation:** Victory will be ours.

# Анализ (русский)

## Ключевая тема 1: Тест

Резюме.
"""
    themes = parse_themes(body)
    assert themes[0]["quotes"][0]["famous"] is True


def test_dashboard_famous_filter():
    r = app.test_client().get("/youtube/")
    assert r.status_code == 200
    html = r.data.decode()
    assert "famous-filter" in html
    assert "toggleFamous" in html
    assert "data-famous=" in html


def test_content_famous_class():
    # find a digest known to contain a catalog phrase
    found = None
    for f in Path("digests").rglob("*.md"):
        text = f.read_text(encoding="utf-8", errors="replace")
        if "победа будет за нами" in text.lower() or "кто не с нами" in text.lower():
            found = f
            break
    if not found:
        # still validate scan API
        assert scan_body_famous('"Победа будет за нами."')
        return
    rel = str(found.relative_to("digests"))
    r = app.test_client().get("/content/" + rel)
    assert r.status_code == 200
    html = r.data.decode()
    assert "famous" in html
    assert "famous-badge" in html or "★" in html


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")


def test_stage_badges_quote_longer_than_index_max_len():
    """Index scan wants punchy fragments; stage still marks the full quote."""
    short = "евразийскую хартию многополярности и многообразия в XXI веке"
    long_ru = "мы подготовили вместе с ними хартию, евразийскую хартию многополярности и многообразия в XXI веке"
    assert match_famous(short) and match_famous(short)["id"] == "mnogopolyarnost_short"
    assert match_famous(long_ru) is None  # over max_len=80 for the index
    qs = tag_quotes([
        {"ru": long_ru, "en": "we prepared a Eurasian charter of multipolarity"},
        {"ru": "ещё одна длинная реплика про многополярный мир и БРИКС", "en": "another multipolar line"},
    ])
    assert qs[0]["famous"] is True
    assert qs[0]["famous_label"] == "Multipolarity"
    assert qs[1]["famous"] is False  # one badge per id
