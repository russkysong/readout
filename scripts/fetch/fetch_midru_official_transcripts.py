#!/usr/bin/env python3
"""Fetch official mid.ru RU|EN stenograms for Lavrov interviews into backfill_transcripts.

Writes:
  backfill_transcripts/{youtube_id}.official.ru.txt + .en.txt   (when YT known)
  backfill_transcripts/mid_{article_id}.official.ru.txt + .en.txt (mid.ru-only digests)
  backfill_transcripts/midru_event_map.json

Uses Camoufox (stealth Firefox) by default — mid.ru usually loads without CAPTCHA.
Falls back to Patchright, then Playwright. If CAPTCHA still appears, use --headed
and solve it in the window, or pass saved HTML via --from-html-ru / --from-html-en.

Usage (repo root):
  python3 scripts/fetch/fetch_midru_official_transcripts.py --list
  python3 scripts/fetch/fetch_midru_official_transcripts.py --discover --pages 50
  python3 scripts/fetch/fetch_midru_official_transcripts.py --fetch
  python3 scripts/fetch/fetch_midru_official_transcripts.py --fetch --famous-only
  python3 scripts/fetch/fetch_midru_official_transcripts.py --fetch --headed --limit 3
  python3 scripts/fetch/fetch_midru_official_transcripts.py \\
    --from-html-ru ~/Downloads/rt-ru.html --from-html-en ~/Downloads/rt-en.html \\
    --article-id 2077070 --video-id 0YNLDJ1Oksc
  python3 scripts/fetch/fetch_midru_official_transcripts.py --map VIDEO=ARTICLE_ID --fetch
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.fetch.fetch_official_transcripts import normalize_stenogram  # noqa: E402

BACKFILL = ROOT / "backfill_transcripts"
MAP_PATH = BACKFILL / "midru_event_map.json"
DIGESTS = ROOT / "digests"

_MID_URL = re.compile(
    r"https?://(?:www\.)?mid\.ru/(ru|en)/press_service/"
    r"((?:minister_speeches|spokesman/(?:briefings|answers))(?:/[^/\s]+)?)/(\d+)/?"
)
_YT = re.compile(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})")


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


def _norm_title(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    for w in (
        "интервью", "министра", "иностранных", "дел", "российской", "федерации",
        "с.в.лаврова", "с в лаврова", "лаврова", "москва", "года", "телеканалу",
        "interview", "foreign", "minister", "lavrov", "sergey", "moscow",
    ):
        s = s.replace(w, " ")
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.U)
    return re.sub(r"\s+", " ", s).strip()


def lavrov_interview_items() -> list[dict]:
    from app import _load_index
    from transcript_view import youtube_id_for_digest

    out = []
    for it in _load_index():
        if it.get("format") != "interview":
            continue
        title = it.get("title") or ""
        rel = it.get("rel") or ""
        src = it.get("source") or ""
        is_lav = (
            "лавров" in title.lower()
            or "lavrov" in title.lower()
            or "mfa_" in rel
            or "midru" in rel
            or "mid.ru" in src
        )
        if not is_lav:
            continue
        vid = youtube_id_for_digest(src, rel)
        mid = None
        m = _MID_URL.search(src)
        if m:
            mid = {"lang": m.group(1), "section": m.group(2), "article_id": m.group(3)}
        out.append({
            **it,
            "video_id": vid,
            "mid": mid,
            "article_id": mid["article_id"] if mid else None,
        })
    return out


def seed_from_corpus(data: dict) -> dict:
    """Seed map from mid.ru sources + title-paired YT digests already in corpus."""
    items = lavrov_interview_items()
    mid_items = [i for i in items if i.get("article_id")]
    yt_items = [i for i in items if i.get("video_id")]

    for i in mid_items:
        aid = i["article_id"]
        entry = data.get(aid) or {}
        entry.update({
            "article_id": aid,
            "section": i["mid"]["section"],
            "rel": i.get("rel"),
            "date": i.get("date"),
            "title": (i.get("title") or "")[:140],
            "has_famous": bool(i.get("has_famous")) or bool(entry.get("has_famous")),
            "status": entry.get("status") or "from_source",
        })
        if i.get("video_id"):
            entry["video_id"] = i["video_id"]
        data[aid] = entry

    from datetime import datetime

    def _ymd(s: str) -> datetime | None:
        try:
            return datetime.strptime((s or "")[:10], "%Y-%m-%d")
        except ValueError:
            return None

    # Mid candidates = corpus mid digests + discovered map entries with titles
    mid_candidates: list[dict] = []
    seen_aids: set[str] = set()
    for m in mid_items:
        aid = m["article_id"]
        seen_aids.add(aid)
        mid_candidates.append({
            "article_id": aid,
            "title": m.get("title") or "",
            "date": m.get("date") or "",
            "section": m["mid"]["section"],
            "has_famous": bool(m.get("has_famous")),
        })
    for aid, e in data.items():
        if aid in seen_aids:
            continue
        title = e.get("title") or ""
        if not _INTERVIEW_TITLE.search(title):
            continue
        mid_candidates.append({
            "article_id": aid,
            "title": title,
            "date": e.get("date") or "",
            "section": e.get("section") or "minister_speeches",
            "has_famous": bool(e.get("has_famous")),
        })

    # Collect candidates, then greedy 1:1 assign by score (unique video_id + article)
    candidates: list[tuple[float, str, dict]] = []
    # Never reassign a video already claimed by any map entry (esp. mapped_manual)
    reserved_vids = {e.get("video_id") for e in data.values() if e.get("video_id")}
    for m in mid_candidates:
        aid = m["article_id"]
        if data.get(aid, {}).get("status") == "mapped_manual":
            continue
        mn = _norm_title(m.get("title") or "")
        md = _ymd(m.get("date") or "")
        if len(mn) < 8:
            continue
        for y in yt_items:
            vid = y["video_id"]
            if vid in reserved_vids:
                continue
            yn = _norm_title(y.get("title") or "")
            if len(yn) < 8:
                continue
            yd = _ymd(y.get("date") or "")
            if md and yd and abs((md - yd).days) > 14:
                continue
            score = SequenceMatcher(None, yn, mn).ratio()
            if yn in mn or mn in yn:
                score = max(score, 0.92)
            # Outlet keyword boost (RT, NBC, Коммерсантъ, …)
            for kw in (
                "rt", "эн би си", "nbc", "коммерсант", "первому каналу", "первого канала",
                "sky news", "скай ньюс", "ирана", "аргументы", "атв", "tucker", "такер",
            ):
                if kw in yn and kw in mn:
                    score = max(score, 0.88)
            if score < 0.78:
                continue
            candidates.append((score, aid, y))

    used_vids: set[str] = set(reserved_vids)
    used_aids: set[str] = {
        aid for aid, e in data.items()
        if e.get("status") == "mapped_manual" and e.get("video_id")
    }
    for score, aid, y in sorted(candidates, key=lambda t: -t[0]):
        if aid in used_aids or y["video_id"] in used_vids:
            continue
        m = next(i for i in mid_candidates if i["article_id"] == aid)
        entry = data.get(aid) or {}
        entry["video_id"] = y["video_id"]
        entry["yt_rel"] = y.get("rel")
        entry["yt_title"] = (y.get("title") or "")[:140]
        entry["pair_score"] = round(score, 3)
        entry.setdefault("article_id", aid)
        entry.setdefault("section", m.get("section") or "minister_speeches")
        entry.setdefault("title", (m.get("title") or "")[:140])
        entry.setdefault("date", m.get("date") or y.get("date"))
        entry["has_famous"] = (
            bool(m.get("has_famous"))
            or bool(y.get("has_famous"))
            or bool(entry.get("has_famous"))
        )
        entry["status"] = "paired"
        data[aid] = entry
        used_vids.add(y["video_id"])
        used_aids.add(aid)
    save_map(data)
    return data


_LIST_ITEM = re.compile(
    r'href="(/ru/press_service/(?:minister_speeches|spokesman/(?:briefings|answers))'
    r'(?:/[^/"]+)*/(\d+)/?)"[^>]*>(.*?)</a>',
    re.I | re.S,
)
_INTERVIEW_TITLE = re.compile(
    r"интервью|фрагмент из интервью|\binterview\b|ответы .+ на вопросы",
    re.I,
)


def _strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _date_from_title(title: str) -> str | None:
    """Best-effort ISO date from Russian mid.ru titles like '5 февраля 2026 года'."""
    months = {
        "января": "01", "февраля": "02", "марта": "03", "апреля": "04",
        "мая": "05", "июня": "06", "июля": "07", "августа": "08",
        "сентября": "09", "октября": "10", "ноября": "11", "декабря": "12",
    }
    m = re.search(
        r"(\d{1,2})\s+(" + "|".join(months) + r")\s+(\d{4})",
        title or "",
        re.I,
    )
    if not m:
        return None
    return f"{m.group(3)}-{months[m.group(2).lower()]}-{int(m.group(1)):02d}"


def discover_from_listings(
    max_pages: int = 40,
    headed: bool = False,
    start_page: int = 1,
) -> dict:
    """Scrape mid.ru minister_speeches listings for interview titles → map."""
    from bs4 import BeautifulSoup

    list_url = "https://mid.ru/ru/press_service/minister_speeches/"
    data = load_map()
    found = 0
    new = 0
    p_ctx, browser_obj, page = _open_browser(headed=headed)
    try:
        page.goto("https://mid.ru/ru/", timeout=90000, wait_until="domcontentloaded")
        time.sleep(10)
        home = page.content()
        if _is_captcha_html(home):
            print("  CAPTCHA on homepage — try again later or use --headed", flush=True)
            return data
        end = start_page + max_pages - 1
        for pagen in range(start_page, end + 1):
            url = list_url if pagen == 1 else f"{list_url}?PAGEN_1={pagen}"
            page.goto(url, timeout=90000, wait_until="domcontentloaded")
            time.sleep(2.5)
            html = page.content()
            if _is_captcha_html(html):
                print(f"  page {pagen}: CAPTCHA — stop", flush=True)
                break
            soup = BeautifulSoup(html, "html.parser")
            page_hits = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                m = re.search(
                    r"/press_service/((?:minister_speeches|spokesman/(?:briefings|answers))"
                    r"(?:/[^/]+)*)/(\d+)/?",
                    href,
                )
                if not m:
                    continue
                section, aid = m.group(1), m.group(2)
                title = _strip_html(a.get_text(" ", strip=True))
                if len(title) < 25 or not _INTERVIEW_TITLE.search(title):
                    continue
                page_hits += 1
                found += 1
                entry = data.get(aid) or {}
                was_new = aid not in data
                entry.update({
                    "article_id": aid,
                    "section": section,
                    "title": title[:200],
                    "date": entry.get("date") or _date_from_title(title),
                    "status": entry.get("status") or "discovered",
                    "has_famous": bool(entry.get("has_famous")),
                })
                data[aid] = entry
                if was_new:
                    new += 1
            print(f"  page {pagen}: interviews={page_hits}", flush=True)
            time.sleep(1.2)
    finally:
        _close_browser(p_ctx, browser_obj)

    save_map(data)
    print(f"discover: interview hits={found} new_articles={new} map_size={len(data)}", flush=True)
    before_paired = sum(1 for e in data.values() if e.get("video_id"))
    data = seed_from_corpus(data)
    after_paired = sum(1 for e in data.values() if e.get("video_id"))
    print(f"paired videos: {before_paired} → {after_paired}", flush=True)
    return data


def unmap_wrong_video_pairs(data: dict | None = None) -> dict:
    """Drop video_id when title outlet clearly disagrees (e.g. RT vs МКП)."""
    data = data if data is not None else load_map()
    # Prefer mapped_manual / higher pair_score when two articles share a video
    by_vid: dict[str, list[str]] = {}
    for aid, e in data.items():
        vid = e.get("video_id")
        if vid:
            by_vid.setdefault(vid, []).append(aid)
    for vid, aids in by_vid.items():
        if len(aids) < 2:
            continue
        # keep mapped_manual, else highest pair_score, else first
        def rank(aid: str) -> tuple:
            e = data[aid]
            return (
                1 if e.get("status") == "mapped_manual" else 0,
                float(e.get("pair_score") or 0),
            )
        keep = max(aids, key=rank)
        for aid in aids:
            if aid == keep:
                continue
            e = data[aid]
            print(f"  unmap {vid} from {aid} (kept on {keep})", flush=True)
            e.pop("video_id", None)
            e.pop("yt_rel", None)
            e.pop("yt_title", None)
            e.pop("pair_score", None)
            if e.get("status") == "paired":
                e["status"] = "from_source"
    save_map(data)
    return data


def _open_browser(headed: bool = False):
    """Prefer Camoufox (clears mid.ru WAF); then Patchright; then Playwright."""
    headless = not headed
    locale = "ru-RU"
    viewport = {"width": 1366, "height": 768}
    ua = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
    )

    try:
        from camoufox.sync_api import Camoufox

        fox = Camoufox(headless=headless, humanize=True, locale=locale)
        browser = fox.__enter__()
        page = browser.new_page()
        print("   browser: Camoufox", flush=True)
        return fox, None, page
    except Exception as e:
        print(f"   Camoufox unavailable ({e}); trying Patchright…", flush=True)

    try:
        from patchright.sync_api import sync_playwright

        p = sync_playwright().start()
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(locale=locale, viewport=viewport, user_agent=ua)
        print("   browser: Patchright", flush=True)
        return p, browser, ctx.new_page()
    except Exception as e:
        print(f"   Patchright unavailable ({e}); trying Playwright…", flush=True)

    from playwright.sync_api import sync_playwright

    p = sync_playwright().start()
    browser = p.chromium.launch(headless=headless)
    ctx = browser.new_context(locale=locale, viewport=viewport, user_agent=ua)
    print("   browser: Playwright", flush=True)
    return p, browser, ctx.new_page()


def _close_browser(p_ctx, browser_obj) -> None:
    try:
        if browser_obj is not None:
            browser_obj.close()
        if p_ctx is not None and hasattr(p_ctx, "stop"):
            p_ctx.stop()
        elif p_ctx is not None and hasattr(p_ctx, "__exit__"):
            p_ctx.__exit__(None, None, None)
    except Exception:
        pass


def _is_captcha_html(html: str) -> bool:
    h = (html or "").lower()
    return "human visitor" in h or "support id" in h or "request rejected" in h


def _wait_out_captcha(page, headed: bool, timeout_s: int = 300) -> str:
    """If CAPTCHA is showing, wait for the user to clear it (headed) or give up."""
    html = page.content()
    if not _is_captcha_html(html):
        return html
    if not headed:
        print(
            "   🔐 CAPTCHA (headless). Re-run with --headed and solve it in the window — "
            "no extra software needed.",
            flush=True,
        )
        return html
    print(
        f"   🔐 CAPTCHA — solve it in the browser window "
        f"(waiting up to {timeout_s}s)…",
        flush=True,
    )
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(2)
        try:
            html = page.content()
        except Exception:
            continue
        if not _is_captcha_html(html):
            print("   ✅ CAPTCHA cleared", flush=True)
            return html
    print("   ❌ CAPTCHA still present after timeout", flush=True)
    return html


def _get_html(page, url: str, headed: bool = False) -> str:
    from discover import _human_behavior

    page.goto(url, timeout=90000, wait_until="domcontentloaded")
    time.sleep(3)
    html = _wait_out_captcha(page, headed=headed)
    if not _is_captcha_html(html):
        _human_behavior(page)
        html = page.content()
    return html


def _extract_text(html: str) -> tuple[str, str]:
    from bs4 import BeautifulSoup
    from analyzer import _extract_from_soup

    title, _date, text = _extract_from_soup(BeautifulSoup(html, "html.parser"))
    return title, text or ""


def fetch_article_pair(
    page, section: str, article_id: str, headed: bool = False
) -> tuple[str, str]:
    """Return (ru_text, en_text); either may be empty."""
    ru_url = f"https://mid.ru/ru/press_service/{section}/{article_id}/"
    en_url = f"https://mid.ru/en/press_service/{section}/{article_id}/"
    ru_html = _get_html(page, ru_url, headed=headed)
    _, ru = _extract_text(ru_html)
    time.sleep(2)
    en_html = _get_html(page, en_url, headed=headed)
    _, en = _extract_text(en_html)
    return ru, en


def write_official(article_id: str, ru: str, en: str, video_id: str | None) -> None:
    BACKFILL.mkdir(parents=True, exist_ok=True)
    ru_n = normalize_stenogram(ru) if ru else ""
    en_n = normalize_stenogram(en) if en else ""
    mid_ru = BACKFILL / f"mid_{article_id}.official.ru.txt"
    mid_en = BACKFILL / f"mid_{article_id}.en.txt"
    if len(ru_n) >= 200:
        mid_ru.write_text(ru_n + "\n", encoding="utf-8")
    if len(en_n) >= 200:
        mid_en.write_text(en_n + "\n", encoding="utf-8")
    if video_id and len(ru_n) >= 200:
        (BACKFILL / f"{video_id}.official.ru.txt").write_text(ru_n + "\n", encoding="utf-8")
        if len(en_n) >= 200:
            (BACKFILL / f"{video_id}.en.txt").write_text(en_n + "\n", encoding="utf-8")


def fetch_all(
    famous_only: bool = False,
    limit: int | None = None,
    force: bool = False,
    headed: bool = False,
) -> None:
    data = seed_from_corpus(load_map())
    targets = []
    for aid, entry in sorted(data.items(), key=lambda x: x[1].get("date") or "", reverse=True):
        if not entry.get("article_id"):
            continue
        if famous_only and not entry.get("has_famous"):
            continue
        targets.append((aid, entry))
    if limit:
        targets = targets[:limit]

    print(f"fetch: {len(targets)} mid.ru articles (headed={headed})", flush=True)
    if not targets:
        return

    p_ctx, browser_obj, page = _open_browser(headed=headed)
    ok = fail = skip = 0
    try:
        # warm up — solve CAPTCHA once here if headed
        _get_html(page, "https://mid.ru/ru/", headed=headed)
        for i, (aid, entry) in enumerate(targets, 1):
            section = entry.get("section") or "minister_speeches"
            vid = entry.get("video_id")
            mid_ru = BACKFILL / f"mid_{aid}.official.ru.txt"
            mid_en = BACKFILL / f"mid_{aid}.en.txt"
            if not force and mid_ru.is_file() and mid_en.is_file():
                skip += 1
                print(f"  [{i}/{len(targets)}] skip {aid} (on disk)", flush=True)
                continue
            try:
                ru, en = fetch_article_pair(page, section, aid, headed=headed)
            except Exception as e:
                fail += 1
                entry["fetch"] = f"error:{e}"
                data[aid] = entry
                save_map(data)
                print(f"  [{i}/{len(targets)}] FAIL {aid}: {e}", flush=True)
                continue
            if len(ru) < 200:
                fail += 1
                entry["fetch"] = "ru_too_short"
                data[aid] = entry
                save_map(data)
                print(f"  [{i}/{len(targets)}] FAIL {aid}: ru_too_short ({len(ru)})", flush=True)
                continue
            write_official(aid, ru, en, vid)
            status = "ok" if len(en) >= 200 else "ru_only"
            entry["fetch"] = status
            entry["ru_chars"] = len(ru)
            entry["en_chars"] = len(en)
            data[aid] = entry
            save_map(data)
            ok += 1
            print(
                f"  [{i}/{len(targets)}] {status.upper()} {aid} "
                f"ru={len(ru)} en={len(en)} yt={vid or '-'}",
                flush=True,
            )
            time.sleep(1.5)
    finally:
        _close_browser(p_ctx, browser_obj)
    print(f"fetch done: ok={ok} skip={skip} fail={fail}", flush=True)


def import_saved_html(
    article_id: str,
    ru_path: str,
    en_path: str | None = None,
    video_id: str | None = None,
    section: str = "minister_speeches",
) -> None:
    """Import official text from HTML files you saved in Safari/Chrome (File → Save)."""
    ru_html = Path(ru_path).read_text(encoding="utf-8", errors="replace")
    _, ru = _extract_text(ru_html)
    en = ""
    if en_path:
        en_html = Path(en_path).read_text(encoding="utf-8", errors="replace")
        _, en = _extract_text(en_html)
    if len(ru) < 200:
        raise SystemExit(
            f"RU HTML extracted only {len(ru)} chars — save the full article page, not the CAPTCHA page."
        )
    write_official(article_id, ru, en, video_id)
    data = load_map()
    entry = data.get(article_id) or {}
    entry.update({
        "article_id": article_id,
        "section": section,
        "video_id": video_id or entry.get("video_id"),
        "fetch": "ok" if len(en) >= 200 else "ru_only",
        "status": entry.get("status") or "imported_html",
        "ru_chars": len(ru),
        "en_chars": len(en),
    })
    data[article_id] = entry
    save_map(data)
    print(
        f"imported mid_{article_id} ru={len(ru)} en={len(en)} yt={video_id or '-'}",
        flush=True,
    )


def apply_maps(pairs: list[str]) -> None:
    data = load_map()
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"--map expects VIDEO_ID=ARTICLE_ID, got {p!r}")
        vid, aid = p.split("=", 1)
        vid, aid = vid.strip(), aid.strip()
        for other_aid, e in data.items():
            if other_aid != aid and e.get("video_id") == vid:
                e.pop("video_id", None)
                e.pop("yt_rel", None)
                e.pop("yt_title", None)
                e.pop("pair_score", None)
                if e.get("status") == "paired":
                    e["status"] = "from_source"
        entry = data.get(aid) or {"article_id": aid, "section": "minister_speeches"}
        entry["article_id"] = aid
        entry["video_id"] = vid
        entry["status"] = "mapped_manual"
        data[aid] = entry
        print(f"mapped {vid} → mid.ru {aid}")
    save_map(data)


def list_targets() -> None:
    data = seed_from_corpus(load_map())
    items = lavrov_interview_items()
    print(f"Lavrov interviews in index: {len(items)}")
    print(f"Mapped mid.ru articles: {len(data)}")
    for aid, e in sorted(data.items(), key=lambda x: x[1].get("date") or "", reverse=True):
        mid_ru = (BACKFILL / f"mid_{aid}.official.ru.txt").is_file()
        print(
            f"  {e.get('date')} {aid} yt={e.get('video_id') or '-':11} "
            f"off={'Y' if mid_ru else 'n'} ★={e.get('has_famous')} "
            f"{(e.get('title') or '')[:55]}"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument(
        "--discover",
        action="store_true",
        help="scrape mid.ru listings for interview titles and pair to YT digests",
    )
    ap.add_argument(
        "--pages",
        type=int,
        default=40,
        help="listing pages to scan with --discover (default 40)",
    )
    ap.add_argument(
        "--start-page",
        type=int,
        default=1,
        help="first listing page for --discover (default 1)",
    )
    ap.add_argument(
        "--headed",
        action="store_true",
        help="visible browser (Camoufox usually works headless; use this if CAPTCHA appears)",
    )
    ap.add_argument("--famous-only", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--map", action="append", default=[], help="VIDEO_ID=ARTICLE_ID")
    ap.add_argument("--seed", action="store_true", help="rebuild map from corpus only")
    ap.add_argument("--from-html-ru", help="saved RU mid.ru article HTML (Safari/Chrome Save As)")
    ap.add_argument("--from-html-en", help="saved EN mid.ru article HTML")
    ap.add_argument("--article-id", help="mid.ru article id for --from-html-*")
    ap.add_argument("--video-id", help="optional YouTube id to also write {vid}.official.*")
    args = ap.parse_args()

    if not (
        args.list or args.fetch or args.map or args.seed or args.from_html_ru or args.discover
    ):
        ap.print_help()
        return 2
    if args.seed or args.list or args.fetch:
        seed_from_corpus(load_map())
        unmap_wrong_video_pairs()
    if args.discover:
        discover_from_listings(
            max_pages=args.pages,
            headed=args.headed,
            start_page=args.start_page,
        )
        unmap_wrong_video_pairs()
    if args.map:
        apply_maps(args.map)
    if args.from_html_ru:
        if not args.article_id:
            raise SystemExit("--from-html-ru requires --article-id")
        import_saved_html(
            args.article_id,
            args.from_html_ru,
            en_path=args.from_html_en,
            video_id=args.video_id,
        )
    if args.list:
        list_targets()
    if args.fetch:
        fetch_all(
            famous_only=args.famous_only,
            limit=args.limit,
            force=args.force,
            headed=args.headed,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
