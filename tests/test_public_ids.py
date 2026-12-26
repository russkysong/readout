#!/usr/bin/env python3
"""Short public digest ids — no path/title leak in the address bar."""
from app import app, digest_public_id


def test_id_stable_and_short():
    rel = "2026-07-09/mfa_africa_trip_roundup_20260709.md"
    a = digest_public_id(rel)
    b = digest_public_id(rel)
    assert a == b
    assert len(a) == 10
    assert a.isalnum()
    assert "/" not in a
    assert "mfa" not in a


def test_index_uses_short_query():
    c = app.test_client()
    r = c.get("/youtube/")
    html = r.data.decode()
    assert "?d=" in html
    assert "data-id=" in html
    # Should not put full .md paths in href query for list items
    assert 'href="?item=' not in html


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("OK", name)
    print("PASS")
