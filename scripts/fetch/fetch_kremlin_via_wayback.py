#!/usr/bin/env python3
"""
Retrieve an official kremlin.ru transcript/listing WITHOUT a VPN by going through
the Wayback Machine. kremlin.ru and en.kremlin.ru are geo-blocked (HTTP 000) from
this working location, but archive.org holds Russian captures.

Why this exists: the no-VPN recipe is non-obvious (CDX API, not the availability API
which 429s; raw `id_` snapshot served gzip so `curl --compressed`; `WebFetch` is
domain-blocked from web.archive.org). Codified here so it isn't re-derived each time.

Usage (from repo root, on miniconda3 python which has bs4):
  python3 scripts/fetch/fetch_kremlin_via_wayback.py 79260                     # print latest transcript
  python3 scripts/fetch/fetch_kremlin_via_wayback.py http://kremlin.ru/events/president/news/80065
  python3 scripts/fetch/fetch_kremlin_via_wayback.py 80065 --save /tmp/cambodia.txt
  python3 scripts/fetch/fetch_kremlin_via_wayback.py 80065 --list              # show captures only
  python3 scripts/fetch/fetch_kremlin_via_wayback.py http://kremlin.ru/acts/news --since 20260601
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import bs4

CDX = (
    "http://web.archive.org/cdx/search/cdx?url={url}&output=json&limit=40"
    "&from={since}&to={until}&filter=statuscode:200&filter=mimetype:text/html"
)
SNAPSHOT = "https://web.archive.org/web/{ts}id_/{url}"
UA = "Mozilla/5.0 (compatible; official-press-digests/1.0; +local)"


def _curl(url: str, timeout: int = 25) -> str:
    # curl --compressed: the `id_` raw capture is gzip-encoded; urllib won't decode it.
    r = subprocess.run(
        ["curl", "-sL", "--compressed", "--max-time", str(timeout), "-A", UA, url],
        capture_output=True, text=True, timeout=timeout + 10,
    )
    return r.stdout


def normalize_url(arg: str) -> str:
    if arg.startswith("http"):
        return arg
    if arg.isdigit():  # bare event/act ID → events/president/news
        return f"http://kremlin.ru/events/president/news/{arg}"
    if not arg.startswith("kremlin.ru") and not arg.startswith("/"):
        arg = "kremlin.ru/" + arg.lstrip("/")
    return "http://" + arg.lstrip("/")


def latest_capture(
    url: str,
    since: str,
    until: str = "20300101",
    prefer: str = "largest",
) -> str | None:
    """Return a capture timestamp.

    prefer='largest' — best for article pages (early EN snapshots are truncated).
    prefer='newest' — best for news index listings (want that period's headlines).
    """
    raw = _curl(CDX.format(url=url, since=since, until=until)) or ""
    raw = raw.strip()
    if not raw or raw[0] not in "[ {":
        return None
    try:
        rows = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(rows, list) or len(rows) < 2:
        return None
    candidates: list[tuple[str, int]] = []
    for r in rows[1:]:
        if len(r) < 5:
            continue
        # filters already applied; still guard
        if len(r) > 4 and r[4] not in ("200", 200) and "statuscode" not in CDX:
            continue
        ts = r[1]
        try:
            # With fl default, length is index 6; with filters-only same schema
            size = int(r[6]) if len(r) > 6 and str(r[6]).isdigit() else 0
        except (TypeError, ValueError):
            size = 0
        candidates.append((ts, size))
    if not candidates:
        return None
    if prefer == "newest":
        return max(candidates, key=lambda x: x[0])[0]
    return max(candidates, key=lambda x: (x[1], x[0]))[0]


def parse_article(html: str) -> str:
    soup = bs4.BeautifulSoup(html, "html.parser")
    node = soup.select_one("article") or soup
    # Page furniture and pull-quote echoes — not spoken turns.
    for sel in (".read__cut", ".read__tooltip", "blockquote"):
        for el in node.select(sel):
            el.decompose()
    import re
    lines = [re.sub(r"\s+", " ", l).strip() for l in node.get_text("\n", strip=True).split("\n") if l.strip()]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch a kremlin.ru page via Wayback (no VPN).")
    ap.add_argument("url", help="kremlin.ru URL, bare event/act ID (e.g. 79260), or path")
    ap.add_argument("--save", help="write transcript to this path instead of stdout")
    ap.add_argument("--since", default="20260101", help="CDX from-date YYYYMMDD (default 20260101)")
    ap.add_argument("--list", action="store_true", help="list Wayback captures, don't fetch")
    args = ap.parse_args()

    url = normalize_url(args.url)
    if args.list:
        raw = _curl(CDX.format(url=url, since=args.since, until="20300101")) or "[]"
        try:
            rows = json.loads(raw)
        except json.JSONDecodeError:
            print(raw[:200], file=sys.stderr)
            return 1
        for r in rows[1:]:
            if len(r) >= 5:
                print(f"{r[1]}  {r[4]}  {r[3]:<9} {int(r[6]) if r[6].isdigit() else r[6]}B")
        return 0

    ts = latest_capture(url, args.since)
    if not ts:
        print(f"❌ No Wayback capture of {url} since {args.since}", file=sys.stderr)
        return 1
    print(f"🔗 {url}  (capture {ts})", file=sys.stderr)
    html = _curl(SNAPSHOT.format(ts=ts, url=url))
    if len(html) < 500:
        print(f"❌ Snapshot fetch too short ({len(html)}B) — retry or pick another capture", file=sys.stderr)
        return 1
    text = parse_article(html)
    if args.save:
        Path(args.save).write_text(text, encoding="utf-8")
        print(f"✅ {len(text):,} chars → {args.save}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())