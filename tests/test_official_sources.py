#!/usr/bin/env python3
"""Verified official URL map — kremlin.ru chips without moving Video-tab items."""
from app import official_url_for_digest


def test_verified_kremlin_stenograms():
    assert official_url_for_digest(
        {"source": "https://www.youtube.com/watch?v=Z8W1jAuXZaM"},
        "2026-09-11/kremlin_Z8W1jAuXZaM.md",
    ) == "http://kremlin.ru/events/president/news/80739"
    assert official_url_for_digest(
        {"source": "https://www.youtube.com/watch?v=ezlo79btdzU"},
        "2026-09-11/kremlin_ezlo79btdzU.md",
    ) == "http://kremlin.ru/events/president/news/80741"
    assert official_url_for_digest(
        {"source": "https://www.youtube.com/watch?v=NrBRb9CswMs"},
        "2026-09-11/kremlin_NrBRb9CswMs.md",
    ) == "http://kremlin.ru/events/president/news/80743"


def test_frontmatter_official_wins():
    assert official_url_for_digest(
        {
            "source": "https://www.youtube.com/watch?v=Z8W1jAuXZaM",
            "official": "http://kremlin.ru/events/president/news/80739",
        },
        "2026-09-11/kremlin_Z8W1jAuXZaM.md",
    ) == "http://kremlin.ru/events/president/news/80739"


def test_unmapped_youtube_stays_empty():
    assert official_url_for_digest(
        {"source": "https://www.youtube.com/watch?v=deMp1wH6_jk"},
        "2026-09-11/mfa_deMp1wH6_jk.md",
    ) == ""
