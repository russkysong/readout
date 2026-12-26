#!/usr/bin/env python3
"""Hot-topic agenda ranking (compute_hot_topics) + dashboard wiring."""
from datetime import date, timedelta

from app import compute_hot_topics


def _item(d: str, *kws: str) -> dict:
    return {"date": d, "keywords": list(kws), "title": d, "display_title": d, "topics": []}


def test_window_anchor_and_ranking():
    # Anchor = 2026-07-01; recent window = 90 days back from that
    anchor = date(2026, 7, 1)
    rec = (anchor - timedelta(days=10)).isoformat()
    older = (anchor - timedelta(days=100)).isoformat()
    items = [
        _item(anchor.isoformat(), "Ukraine", "sanctions"),
        _item(rec, "Ukraine", "Africa"),
        _item(rec, "Africa", "Sahel"),
        _item(rec, "Africa"),
        _item(older, "Syria", "Syria", "Ukraine"),  # Syria heavy in older only once each item
        _item(older, "Syria"),
        _item(older, "Syria"),
        _item(older, "Syria"),
        _item(older, "Ukraine"),
    ]
    # normalize: each item once — fix Syria count
    items = [
        _item(anchor.isoformat(), "Ukraine", "sanctions"),
        _item(rec, "Ukraine", "Africa"),
        _item(rec, "Africa", "Sahel"),
        _item(rec, "Africa"),
        _item(older, "Syria"),
        _item(older, "Syria"),
        _item(older, "Syria"),
        _item(older, "Syria"),
        _item(older, "Ukraine"),
    ]
    hot = compute_hot_topics(items, window_days=90, limit=8, min_count=2)
    labels = [h["label"] for h in hot]
    assert "Africa" in labels
    assert "Lavrov" not in labels
    # Africa appears 3× in recent; should outrank or at least appear with rising
    africa = next(h for h in hot if h["label"] == "Africa")
    assert africa["count"] == 3
    assert africa["rising"] is True  # 3 recent vs 0 older


def test_excludes_person_tags():
    items = [
        _item("2026-06-01", "Lavrov", "Ukraine"),
        _item("2026-06-02", "Lavrov", "Ukraine"),
        _item("2026-06-03", "Putin", "NATO"),
        _item("2026-06-04", "NATO", "Ukraine"),
    ]
    hot = compute_hot_topics(items, window_days=90, min_count=2)
    labels = {h["label"] for h in hot}
    assert "Lavrov" not in labels
    assert "Putin" not in labels
    assert "Ukraine" in labels


def test_empty_items():
    assert compute_hot_topics([]) == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
