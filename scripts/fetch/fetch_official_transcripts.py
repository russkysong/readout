#!/usr/bin/env python3
"""Fetch official kremlin.ru RU|EN stenograms into backfill_transcripts.

Resolves YouTube video → kremlin event id (description link or map JSON),
pulls both languages via Wayback, normalizes speaker turns when possible,
writes:
  backfill_transcripts/{vid}.official.ru.txt
  backfill_transcripts/{vid}.en.txt
  backfill_transcripts/kremlin_event_map.json

Usage (repo root):
  python3 scripts/fetch/fetch_official_transcripts.py --discover          # scan YT descriptions
  python3 scripts/fetch/fetch_official_transcripts.py --fetch             # fetch mapped ids
  python3 scripts/fetch/fetch_official_transcripts.py --discover --fetch  # both
  python3 scripts/fetch/fetch_official_transcripts.py --fetch --vid ncPW2pyOzJU
  python3 scripts/fetch/fetch_official_transcripts.py --map ncPW2pyOzJU=73411 --fetch
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.fetch.fetch_kremlin_via_wayback import (  # noqa: E402
    latest_capture,
    normalize_url,
    parse_article,
    _curl,
    SNAPSHOT,
)

BACKFILL = ROOT / "backfill_transcripts"
MAP_PATH = BACKFILL / "kremlin_event_map.json"
EVENT_IN_TEXT = re.compile(
    r"(?:https?://)?(?:en\.)?kremlin\.ru/events/president/news/(\d+)"
    r"|/events/president/news/(\d+)"
)
YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/live/)([A-Za-z0-9_-]{11})")
KREMLIN_STEM = re.compile(r"(?:kremlin_|yt_)([A-Za-z0-9_-]{11})")

_PAGE_FOOTER = re.compile(
    r"(?:Publication status|Статус материала|Direct link:|Ссылка на материал:|"
    r"Text version|Текстовая версия|Published in sections:|Опубликован в разделах:).*$",
    re.I | re.S,
)
_CHROME = re.compile(
    r"^(?:"
    r"President of Russia|Президент России|"
    r"Events|События|News|Новости|"
    r"Share|Поделиться|Print|Печать|"
    r"See also|Смотрите также|"
    r"http://(?:en\.)?kremlin\.ru\S*"
    r")$",
    re.I,
)
_SEE_ALSO_HEAD = re.compile(r"^(?:See also|Смотрите также)$", re.I)
_GENERIC_SPEAKER = frozenset(
    {"вопрос", "ответ", "question", "answer", "реплика", "remark", "comment"}
)
# Interpreted speech marker that kremlin.ru sets between the name and ":".
_AS_TRANSLATED = re.compile(r"^\((?:как переведено|as interpreted)\)$", re.I)
# Speaker labels on their own line (Wayback often splits "Name" / ":")
_SPEAKER_ONLY = re.compile(
    r"^("
    r"(?:[A-ZА-ЯЁ]\.)?[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё.\-']{0,40}"
    r"(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё.\-']{0,24}){0,4}"
    r")$"
)
_MIN_DIALOGUE = 5
_MAX_SPEAKER_LEN = 80
UA = "Mozilla/5.0 (compatible; official-press-digests/1.0; +local)"


def load_map() -> dict:
    if MAP_PATH.is_file():
        return json.loads(MAP_PATH.read_text(encoding="utf-8"))
    return {}


def save_map(data: dict) -> None:
    BACKFILL.mkdir(parents=True, exist_ok=True)
    MAP_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def youtube_id_from_item(item: dict) -> str | None:
    src = item.get("source") or ""
    m = YT_ID.search(src)
    if m:
        return m.group(1)
    stem = Path(item.get("rel") or "").stem
    m = KREMLIN_STEM.search(stem)
    return m.group(1) if m else None


def kremlin_youtube_items() -> list[dict]:
    from app import _load_index

    out = []
    for it in _load_index():
        if "kremlin_" not in (it.get("rel") or ""):
            continue
        if "youtube" not in (it.get("source") or ""):
            continue
        vid = youtube_id_from_item(it)
        if vid:
            out.append({**it, "video_id": vid})
    return out


def yt_description(vid: str, timeout: int = 90) -> str:
    r = subprocess.run(
        [
            "yt-dlp",
            "--skip-download",
            "--print",
            "%(description)s",
            f"https://www.youtube.com/watch?v={vid}",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return r.stdout or ""


def event_id_from_description(desc: str) -> str | None:
    m = EVENT_IN_TEXT.search(desc or "")
    if not m:
        return None
    return next(g for g in m.groups() if g)


def fetch_page(url: str, since: str) -> str | None:
    url = normalize_url(url)
    ts = latest_capture(url, since)
    if not ts:
        return None
    html = _curl(SNAPSHOT.format(ts=ts, url=url))
    if len(html) < 500:
        return None
    return parse_article(html)


def _strip_chrome(raw: str) -> str:
    raw = _PAGE_FOOTER.sub("", raw or "")
    lines: list[str] = []
    skip_next = False
    for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = re.sub(r"\s+", " ", ln).strip()
        if not s:
            continue
        if skip_next:
            skip_next = False
            # Drop the furniture link under See also, not a speaker turn.
            if _split_speaker_line(s) is None and not _SPEAKER_ONLY.match(s.rstrip(":").strip()):
                continue
        if _SEE_ALSO_HEAD.match(s) or _CHROME.match(s):
            if _SEE_ALSO_HEAD.match(s) or s.lower() in {"see also", "смотрите также"}:
                skip_next = True
            continue
        if s.startswith("Краткая справка"):
            continue
        lines.append(s)
    return "\n".join(lines)


def _trailing_personal_name(label: str) -> str | None:
    """From a long job-title label, keep the trailing personal name when present."""
    parts = label.split()
    if len(parts) < 2:
        return None
    tail = parts[-2:]
    # ALL-CAPS English names (KEVIN OWEN) or initialled Cyrillic (В. Путин)
    if all(re.fullmatch(r"[A-Z][A-Z'\-]*", p) for p in tail):
        return " ".join(tail)
    if all(re.fullmatch(r"(?:[A-ZА-ЯЁ]\.)+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё'\-]*|[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё'\-]+", p) for p in tail):
        return " ".join(tail)
    return " ".join(tail) if len(label) > _MAX_SPEAKER_LEN else None


def _split_speaker_line(ln: str) -> tuple[str, str] | None:
    """Return (speaker, rest) if line looks like a stenogram speaker label."""
    if ":" not in ln:
        return None
    left, _, right = ln.partition(":")
    left, right = left.strip(), right.strip()
    if not left or len(left) > 160:
        return None
    if left.startswith("http") or re.fullmatch(r"\d{1,2}:\d{2}", left):
        return None
    # Generic Q/A markers stay in the spoken body, not as speakers.
    bare = re.sub(r"\s*\((?:как переведено|as interpreted)\)$", "", left, flags=re.I)
    if bare.casefold() in _GENERIC_SPEAKER:
        return None
    # Long job-title intros: keep the trailing personal name
    if len(left) > _MAX_SPEAKER_LEN or left.count(" ") > 6:
        trimmed = _trailing_personal_name(left)
        if not trimmed:
            return None
        left = trimmed
    if left.count(" ") > 6:
        return None
    if not re.search(r"[A-Za-zА-Яа-яЁё]", left):
        return None
    if left[0].islower():
        return None
    return left, right


def _coalesce_speaker_breaks(text: str) -> str:
    """Join 'First\\nLast\\n:' / 'В.\\nПутин:' fragments common in Wayback dumps."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        # A label starts on a name-like line; a sentence never absorbs the
        # next speaker's name.
        if not _SPEAKER_ONLY.match(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        # Look ahead for Name pieces + optional ":"
        chunk = [lines[i]]
        j = i + 1
        while j < len(lines) and j <= i + 5:
            if lines[j] == ":" or lines[j].startswith(":"):
                chunk.append(lines[j])
                j += 1
                break
            # "Х.Ван Ромпёй" / "(как переведено)" / ":" arrive as three lines.
            if _AS_TRANSLATED.match(lines[j]):
                chunk.append(lines[j])
                j += 1
                continue
            if _SPEAKER_ONLY.match(lines[j]) and len(lines[j]) < 60:
                # tentative continuation of a multi-word name
                chunk.append(lines[j])
                j += 1
                continue
            break
        joined = " ".join(chunk)
        joined = re.sub(r"\s+:", ":", joined)
        joined = re.sub(r":\s*", ": ", joined, count=1)
        # Collapse "В . Путин" / "В. Путин"
        joined = re.sub(r"\b([A-ZА-ЯЁ])\s*\.\s*", r"\1.", joined)
        out.append(joined.strip())
        i = j if j > i else i + 1
    return "\n".join(out)


def normalize_stenogram(raw: str) -> str:
    """Return Speaker: text lines when dialogue; else cleaned prose paragraphs."""
    text = _strip_chrome(raw)
    text = _coalesce_speaker_breaks(text)
    turns: list[tuple[str, str]] = []
    cur_speaker: str | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal cur_speaker, buf
        if cur_speaker is None:
            buf = []
            return
        body = " ".join(buf).strip()
        body = re.sub(r"\s+", " ", body)
        # BeautifulSoup often emits link text and trailing "." on separate lines.
        body = re.sub(r"\s+([.,;:!?…])", r"\1", body)
        if body:
            turns.append((cur_speaker, body))
        buf = []

    for ln in text.split("\n"):
        sp = _split_speaker_line(ln)
        if sp:
            flush()
            cur_speaker, rest = sp
            buf = [rest] if rest else []
            continue
        if cur_speaker is not None:
            buf.append(ln)
        else:
            buf.append(ln)

    flush()
    # If we never saw a speaker, treat leftover as prose
    if len(turns) < _MIN_DIALOGUE:
        paras = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
        if len(paras) <= 1:
            blob = re.sub(r"\s+", " ", text).strip()
            return blob
        return "\n\n".join(re.sub(r"\s+", " ", p) for p in paras)

    # Merge consecutive same speaker
    merged: list[tuple[str, str]] = []
    for sp, body in turns:
        if merged and merged[-1][0] == sp:
            merged[-1] = (sp, (merged[-1][1] + " " + body).strip())
        else:
            merged.append((sp, body))
    return "\n\n".join(f"{sp}: {body}" for sp, body in merged)


def since_for_digest(date: str) -> str:
    """Wide CDX from-date so sparse en.kremlin.ru captures still match."""
    d = (date or "").replace("-", "")[:8]
    if len(d) == 8 and d.isdigit():
        y = max(int(d[:4]) - 1, 2010)
        return f"{y}0101"
    return "20100101"


def fetch_page_with_fallbacks(url: str, since: str) -> str | None:
    """Try primary since, then one older CDX window."""
    for s in (since, "20100101"):
        text = fetch_page(url, s)
        if text:
            return text
        time.sleep(0.25)
    return None


def write_pair(vid: str, ru: str, en: str) -> None:
    BACKFILL.mkdir(parents=True, exist_ok=True)
    (BACKFILL / f"{vid}.official.ru.txt").write_text(ru + "\n", encoding="utf-8")
    (BACKFILL / f"{vid}.en.txt").write_text(en + "\n", encoding="utf-8")


def discover(limit: int | None = None, sleep: float = 0.3) -> dict:
    data = load_map()
    items = kremlin_youtube_items()
    if limit:
        items = items[:limit]
    print(f"discover: {len(items)} kremlin YouTube digests", flush=True)
    hits = 0
    for i, it in enumerate(items, 1):
        vid = it["video_id"]
        entry = data.get(vid) or {}
        if entry.get("event_id"):
            hits += 1
            continue
        try:
            desc = yt_description(vid)
        except Exception as e:
            print(f"  [{i}/{len(items)}] {vid} yt-dlp error: {e}", flush=True)
            entry["status"] = f"yt_error:{e}"
            data[vid] = entry
            continue
        eid = event_id_from_description(desc)
        entry.update({
            "rel": it.get("rel"),
            "date": it.get("date"),
            "title": (it.get("title") or "")[:120],
        })
        if eid:
            entry["event_id"] = eid
            entry["status"] = "mapped"
            hits += 1
            print(f"  [{i}/{len(items)}] HIT {vid} → {eid}", flush=True)
        else:
            entry["status"] = "no_event_in_description"
            if i % 20 == 0 or i == len(items):
                print(f"  [{i}/{len(items)}] …", flush=True)
        data[vid] = entry
        save_map(data)
        if sleep:
            time.sleep(sleep)
    print(f"discover done: {hits} mapped / {len(items)}", flush=True)
    return data


def fetch_one(vid: str, event_id: str, since: str, force: bool = False) -> str:
    ru_path = BACKFILL / f"{vid}.official.ru.txt"
    en_path = BACKFILL / f"{vid}.en.txt"
    if not force and ru_path.is_file() and en_path.is_file():
        return "exists"

    ru_raw = fetch_page_with_fallbacks(
        f"http://kremlin.ru/events/president/news/{event_id}", since
    )
    if not ru_raw:
        return "no_ru_capture"
    en_raw = fetch_page_with_fallbacks(
        f"http://en.kremlin.ru/events/president/news/{event_id}", since
    )

    ru = normalize_stenogram(ru_raw)
    if len(ru) < 200:
        return "too_short"
    BACKFILL.mkdir(parents=True, exist_ok=True)
    ru_path.write_text(ru + "\n", encoding="utf-8")
    if en_raw:
        en = normalize_stenogram(en_raw)
        if len(en) >= 200:
            en_path.write_text(en + "\n", encoding="utf-8")
            return "ok"
        return "en_too_short"
    return "ru_only"


def fetch_all(
    only_vid: str | None = None,
    force: bool = False,
    sleep: float = 0.5,
) -> None:
    data = load_map()
    items = [(v, e) for v, e in data.items() if e.get("event_id")]
    if only_vid:
        items = [(v, e) for v, e in items if v == only_vid]
        if only_vid not in data or not data[only_vid].get("event_id"):
            print(f"no event_id mapped for {only_vid}", file=sys.stderr)
            return
    print(f"fetch: {len(items)} mapped videos", flush=True)
    ok = fail = skip = 0
    for i, (vid, entry) in enumerate(items, 1):
        eid = entry["event_id"]
        since = since_for_digest(entry.get("date") or "")
        status = fetch_one(vid, eid, since, force=force)
        entry["fetch"] = status
        data[vid] = entry
        save_map(data)
        if status == "ok":
            ok += 1
            print(f"  [{i}/{len(items)}] OK {vid} event {eid}", flush=True)
        elif status == "ru_only":
            ok += 1
            print(f"  [{i}/{len(items)}] OK-RU {vid} event {eid} (no EN capture)", flush=True)
        elif status == "exists":
            skip += 1
            print(f"  [{i}/{len(items)}] skip {vid} (already on disk)", flush=True)
        else:
            fail += 1
            print(f"  [{i}/{len(items)}] FAIL {vid} event {eid}: {status}", flush=True)
        if sleep and status != "exists":
            time.sleep(sleep)
    print(f"fetch done: ok={ok} skip={skip} fail={fail}", flush=True)


def apply_cli_maps(pairs: list[str]) -> None:
    data = load_map()
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"--map expects vid=event_id, got {p!r}")
        vid, eid = p.split("=", 1)
        vid, eid = vid.strip(), eid.strip()
        entry = data.get(vid) or {}
        entry["event_id"] = eid
        entry["status"] = "mapped_manual"
        data[vid] = entry
        print(f"mapped {vid} → {eid}")
    save_map(data)


_RU_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
_DATE_IN_LISTING = re.compile(
    r"(\d{1,2})\s+(" + "|".join(_RU_MONTHS) + r")\s+(\d{4})",
    re.I,
)


def _norm_title(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"\d{1,2}\s+[а-я]+(?:\s+\d{4})?", " ", s)  # "4 июня 2026"
    s = re.sub(r"\d{4}-\d{2}-\d{2}", " ", s)
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def _parse_iso_date(s: str) -> str | None:
    """Return YYYYMMDD or None."""
    d = (s or "").replace("-", "")[:8]
    return d if len(d) == 8 and d.isdigit() else None


def _listing_events(html: str, fallback_ymd: str) -> list[dict]:
    """Parse news index HTML → [{event_id, title, date_ymd}, ...]."""
    import bs4

    soup = bs4.BeautifulSoup(html, "html.parser")
    out: list[dict] = []
    for a in soup.select('a[href*="/events/president/news/"]'):
        href = a.get("href") or ""
        m = re.search(r"/events/president/news/(\d+)", href)
        if not m:
            continue
        raw = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        date_ymd = fallback_ymd
        dm = _DATE_IN_LISTING.search(raw)
        if dm:
            day, mon, year = int(dm.group(1)), _RU_MONTHS[dm.group(2).lower()], int(dm.group(3))
            date_ymd = f"{year:04d}{mon:02d}{day:02d}"
        title = re.split(
            r"\d{1,2}\s+[А-Яа-яA-Za-z]+(?:\s+\d{4})?\s*(?:года)?\s*,?\s*\d{1,2}:\d{2}",
            raw,
        )[0]
        title = re.sub(r"\s+\d{4}-\d{2}-\d{2}.*$", "", title).strip()
        if len(title) >= 12:
            out.append({"event_id": m.group(1), "title": title, "date_ymd": date_ymd})
    return out


def build_title_catalog(snapshots: int = 16) -> list[dict]:
    """List of {event_id, title, date_ymd} from Wayback news-index snapshots."""
    catalog: list[dict] = []
    seen_ids: set[str] = set()
    url = "http://kremlin.ru/events/president/news"
    windows = [
        ("20260501", "20260701"),
        ("20260101", "20260301"),
        ("20250901", "20251101"),
        ("20250501", "20250701"),
        ("20250101", "20250301"),
        ("20240901", "20241101"),
        ("20240501", "20240701"),
        ("20240101", "20240301"),
        ("20230901", "20231101"),
        ("20230501", "20230701"),
        ("20230101", "20230301"),
        ("20220901", "20221101"),
        ("20220501", "20220701"),
        ("20220101", "20220301"),
        ("20210901", "20211101"),
        ("20210101", "20210301"),
        ("20200201", "20200401"),
        ("20190201", "20190401"),
    ]
    for since, until in windows[:snapshots]:
        ts = latest_capture(url, since, until, prefer="newest")
        if not ts:
            print(f"  catalog miss listing {since}-{until}", flush=True)
            continue
        html = _curl(SNAPSHOT.format(ts=ts, url=url))
        if len(html) < 500:
            continue
        mid = since[:6] + "15"
        found = _listing_events(html, mid)
        added = 0
        for row in found:
            if row["event_id"] in seen_ids:
                continue
            seen_ids.add(row["event_id"])
            catalog.append(row)
            added += 1
        print(
            f"  catalog +{added} (page {len(found)}) "
            f"{since}-{until} ts={ts} total={len(catalog)}",
            flush=True,
        )
        time.sleep(0.35)
    return catalog


def match_titles(rematch: bool = False) -> dict:
    """Map digests to event ids via title + date proximity against news listings."""
    from difflib import SequenceMatcher
    from datetime import datetime

    data = load_map()
    if rematch:
        cleared = 0
        for vid, entry in list(data.items()):
            if entry.get("status") == "mapped_title":
                for k in ("event_id", "title_score", "matched_title", "fetch", "date_gap_days"):
                    entry.pop(k, None)
                entry["status"] = "cleared_for_rematch"
                # Drop possibly wrong official pairs from the prior loose match
                for suffix in (".official.ru.txt", ".en.txt"):
                    p = BACKFILL / f"{vid}{suffix}"
                    if p.is_file() and vid != "ncPW2pyOzJU":
                        p.unlink()
                cleared += 1
                data[vid] = entry
        save_map(data)
        print(f"rematch: cleared {cleared} title maps", flush=True)

    items = kremlin_youtube_items()
    print("match-titles: building catalog from Wayback news listings…", flush=True)
    catalog = build_title_catalog()
    if not catalog:
        print("match-titles: empty catalog", flush=True)
        return data

    def days_apart(a: str, b: str) -> int:
        try:
            da = datetime.strptime(a, "%Y%m%d")
            db = datetime.strptime(b, "%Y%m%d")
            return abs((da - db).days)
        except ValueError:
            return 9999

    hits = 0
    for it in items:
        vid = it["video_id"]
        entry = data.get(vid) or {}
        entry.setdefault("rel", it.get("rel"))
        entry.setdefault("date", it.get("date"))
        entry.setdefault("title", (it.get("title") or "")[:120])
        if entry.get("event_id"):
            data[vid] = entry
            continue
        title = it.get("title") or entry.get("title") or ""
        nt = _norm_title(title)
        digest_ymd = _parse_iso_date(it.get("date") or entry.get("date") or "")
        if len(nt) < 12 or not digest_ymd:
            entry.setdefault("status", "no_title_match")
            data[vid] = entry
            continue

        best = None  # (score, date_penalty, eid, cat_title)
        for row in catalog:
            cn = _norm_title(row["title"])
            if len(cn) < 12:
                continue
            if nt == cn or (len(nt) >= 20 and (nt in cn or cn in nt)):
                score = 0.96
            else:
                score = SequenceMatcher(None, nt, cn).ratio()
            if score < 0.88:
                continue
            gap = days_apart(digest_ymd, row["date_ymd"])
            # Recurring annual events: require date proximity
            if gap > 60:
                continue
            cand = (score, -gap, row["event_id"], row["title"])
            if best is None or cand[:2] > best[:2]:
                best = cand

        if best:
            score, neg_gap, eid, matched = best
            entry["event_id"] = eid
            entry["status"] = "mapped_title"
            entry["title_score"] = round(score, 3)
            entry["date_gap_days"] = -neg_gap
            entry["matched_title"] = matched[:120]
            hits += 1
            print(
                f"  HIT {vid} → {eid} ({score:.2f}, Δ{-neg_gap}d) {title[:50]!r}",
                flush=True,
            )
        else:
            entry.setdefault("status", "no_title_match")
        data[vid] = entry
    save_map(data)
    print(f"match-titles done: {hits} new maps (catalog {len(catalog)})", flush=True)
    return data


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--discover", action="store_true", help="scan YT descriptions for event links")
    ap.add_argument(
        "--match-titles",
        action="store_true",
        help="map digests via title match against kremlin news listings",
    )
    ap.add_argument(
        "--rematch",
        action="store_true",
        help="with --match-titles: clear prior title maps and rebuild",
    )
    ap.add_argument("--fetch", action="store_true", help="fetch official RU+EN for mapped ids")
    ap.add_argument("--map", action="append", default=[], help="vid=event_id (repeatable)")
    ap.add_argument("--vid", help="only fetch this video id")
    ap.add_argument("--force", action="store_true", help="re-fetch even if files exist")
    ap.add_argument("--limit", type=int, help="limit discover scan")
    ap.add_argument("--seed-tucker", action="store_true", help="ensure Tucker map entry")
    args = ap.parse_args()

    if args.seed_tucker or args.map or args.discover or args.match_titles or args.fetch:
        pass
    else:
        ap.print_help()
        return 2

    if args.seed_tucker:
        apply_cli_maps(["ncPW2pyOzJU=73411"])
    if args.map:
        apply_cli_maps(args.map)
    if args.discover:
        discover(limit=args.limit)
    if args.match_titles:
        match_titles(rematch=args.rematch)
    if args.fetch:
        fetch_all(only_vid=args.vid, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
