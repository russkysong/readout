#!/usr/bin/env python3
"""Balanced search polish: typeahead markup + digests-index famous parity."""
from app import app


def test_search_suggest_markup():
    r = app.test_client().get("/youtube/")
    assert r.status_code == 200
    html = r.data.decode()
    assert 'id="search-suggest"' in html
    assert 'id="search-match-chip"' in html
    assert 'id="list-empty"' in html
    assert "SEARCH_KEYWORDS" in html
    assert "onSearchInput" in html
    assert "pickSuggest" in html
    assert 'placeholder="Search titles & topics…"' in html
    assert "DIGEST_INDEX_URL" in html
    assert "bootDigestList" in html
    assert "/digests-index.json" in html  # one merged list


def test_digest_list_skeleton_markup():
    """Sidebar shows DigestListSkeleton row bones while index hydrates."""
    from pathlib import Path
    r = app.test_client().get("/youtube/")
    assert r.status_code == 200
    html = r.data.decode()
    assert 'id="list-loading"' in html
    assert 'digest-list-skel' in html
    assert 'skel-digest-row' in html
    assert 'aria-busy="true"' in html
    assert 'aria-label="Loading"' in html
    assert "Loading digests" not in html
    assert html.count("skel-digest-row") == 8
    # Panel reading-pane skeleton helper kept
    assert "function skeletonHtml()" in html
    assert 'class="skel w40"' in html or "skel w40" in html
    css = (Path(__file__).resolve().parents[1] / "static/css/readout.css").read_text(encoding="utf-8")
    assert ".skel-digest-row" in css
    assert ".digest-list-skel" in css
    assert "prefers-reduced-motion" in css
    # Reduced-motion kills shimmer on .skel without dropping the global nuke
    assert "background-image: none" in css
    assert "animation-duration: 0.001ms" in css


def test_articles_index_route():
    r = app.test_client().get("/digests-index-articles.json")
    assert r.status_code == 200
    data = r.get_json()
    assert data["kind"] == "article"
    assert data["count"] == len(data["items"])
