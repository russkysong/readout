import re

import topic_pages as tp

DEFN = {
    "slug": "ai",
    "title_en": "Artificial intelligence",
    "title_ru": "Искусственный интеллект",
    "scope_en": "Scope.",
    "match": {"title": ["artificial intelligence", "искусственн\\w* интеллект"], "title_exact": ["\\bAI\\b"]},
    "threads": [
        {"key": "rules", "en": "International rules", "terms": ["governance", "regulat", "\\bUN\\b"]},
        {"key": "economy", "en": "Economy", "terms": ["econom", "state governance"]},
    ],
    "pins": [{"digest": "d2", "ru": "Второе"}],
    "exclude": [{"digest": "d1", "theme": 3}],
}


def _theme(n, title_en, quotes=(), summary_en=""):
    return {"n": n, "title_en": title_en, "title_ru": "", "summary_en": summary_en, "summary_ru": "",
            "quotes": [{"ru": ru, "en": en} for ru, en in quotes]}


def _item(pid, date, category="putin_briefing", fmt="briefing"):
    return {"id": pid, "date": date, "categories": [category], "category": category, "format": fmt,
            "display_title": f"Event {pid}", "official": ""}


DIGESTS = {
    "d1": ([_theme(1, "AI governance at the UN", [("Первое.", "First.")]),
            _theme(2, "Sanctions", [("Не про ИИ.", "Not AI.")]),
            _theme(3, "AI and the economy", [("Исключено.", "Excluded.")])], "В.В.Путин"),
    "d2": ([_theme(4, "State governance and AI in the economy", [("Второе.", "Second."), ("Третье.", "Third."),
                                                                 ("Четвёртое.", "Fourth.")])],
           "S.V. Lavrov; Archbishop Paul Gallagher"),
    # Same event as d1 published twice: every quote already shown → theme dropped.
    "d3": ([_theme(1, "Artificial intelligence governance", [("Первое.", "First.")])], "В.В.Путин"),
    "d4": (None, ""),
}
ITEMS = [_item("d2", "2026-09-01", "meeting", "meeting"), _item("d1", "2024-05-01"), _item("d3", "2024-05-01"),
         _item("d4", "2022-01-01")]


def _build():
    return tp.build_topic(DEFN, ITEMS, lambda it: DIGESTS[it["id"]])


def test_matches_titles_and_respects_exclude_and_duplicates():
    v = _build()
    assert [(e["id"], e["n"]) for e in v["entries"]] == [("d2", 4), ("d1", 1)]
    assert v["n_themes"] == 2 and v["n_digests"] == 2 and v["n_quotes"] == 4


def test_thread_goes_to_most_hits_and_quotes_are_capped():
    d2, d1 = _build()["entries"]
    assert d1["thread"] == "rules"
    assert d2["thread"] == "economy"          # "state governance" + "econom" beat "governance"
    assert len(d2["quotes"]) == tp.QUOTES_SHOWN and d2["more"] == 1


def test_speaker_comes_from_speaker_line_and_flags_several_people():
    d2, d1 = _build()["entries"]
    assert (d2["speaker"], d2["with_others"]) == ("Lavrov", True)
    assert (d1["speaker"], d1["with_others"]) == ("Putin", False)


def test_coverage_fills_empty_years_and_pins_resolve():
    v = _build()
    assert [(c["year"], c["n"]) for c in v["coverage"]] == [("2024", 1), ("2025", 0), ("2026", 1)]
    assert [p["quote"]["en"] for p in v["pins"]] == ["Second."]


def test_several_speakers_ignores_titles_and_interviewers():
    assert not tp.several_speakers("Vladimir Putin, President of Russia")
    assert not tp.several_speakers("S.V. Lavrov; RBC interviewer")
    assert not tp.several_speakers("В.В.Путин")
    assert tp.several_speakers("Vladimir Putin, Herman Gref, Maxim Oreshkin")
    assert tp.several_speakers("BRICS heads of state and summit officials")


def test_ai_definition_loads_and_compiles():
    defs = tp.load_defs()
    assert "ai" in defs
    pats, threads = tp._compile(defs["ai"])
    assert pats and {t["key"] for t in threads} >= {"rules", "economy"}


def test_not_title_keeps_a_theme_out_and_quotes_shown_caps_quotes():
    defn = {**DEFN, "match": {**DEFN["match"], "not_title": ["at the UN"]}, "quotes_shown": 1}
    v = tp.build_topic(defn, ITEMS, lambda it: DIGESTS[it["id"]])
    # d1 #1 is kept out, so d3's copy of the same quote is no longer a duplicate.
    assert [(e["id"], e["n"]) for e in v["entries"]] == [("d2", 4), ("d3", 1)]
    d2 = v["entries"][0]
    assert len(d2["quotes"]) == 1 and d2["more"] == 2


def test_every_topic_file_is_well_formed():
    defs = tp.load_defs()
    assert {"ai", "religion", "china", "india", "africa", "arctic", "nuclear", "sanctions", "memory"} <= set(defs)
    for slug, d in defs.items():
        assert d.get("kind", "theme") in ("theme", "relations"), slug
        assert d.get("title_en") and d.get("title_ru") and d.get("scope_en"), slug
        pats, threads = tp._compile(d)
        tp._not_pats(d)
        keys = [t["key"] for t in threads]
        assert pats and len(keys) == len(set(keys)) and "other" not in keys, slug
        for pin in d.get("pins") or []:
            assert pin.get("digest") and pin.get("ru"), slug
        for ex in d.get("exclude") or []:
            assert ex.get("digest") and int(ex.get("theme")), slug


def test_topic_routes_render(monkeypatch):
    import app as app_module
    view = _build()
    monkeypatch.setattr(app_module, "_topic_views", lambda: ({"ai": DEFN}, {"ai": view}))
    client = app_module.app.test_client()
    hub = client.get("/topics/")
    hub_html = hub.data.decode()
    assert hub.status_code == 200 and 'href="/topics/ai/"' in hub_html
    assert ">Themes</h2>" in hub_html and "Countries and regions" not in hub_html
    page = client.get("/topics/ai/")
    html = page.data.decode()
    assert page.status_code == 200
    assert 'href="/d/d1#theme-1"' in html and "Key lines" in html
    assert "+ others" in html and "1 more quote in the summary" in html
    # Readers see "summary"; "digest" stays in URLs, ids and class names only.
    for text in (hub_html, html):
        assert not re.search(r">[^<]*\bdigests?\b", text, re.I)
    # Year bars filter the list; an empty year cannot be picked.
    assert 'data-year="2024"' in html and 'class="tp-cov-col" data-year="2025" aria-pressed="false" disabled' in html
    assert client.get("/topics/nope/").status_code == 404
