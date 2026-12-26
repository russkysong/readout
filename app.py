import hashlib
import json
import math
import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import bleach
import markdown as md_lib
from flask import Flask, abort, jsonify, render_template, request

from analyzer import detect_category, detect_counterpart, detect_format
from digest_format import (  # noqa: F401 — re-exported for tests/scripts
    _EN_THEME,
    _RU_SECTION,
    _RU_THEME,
    _clean_summary,
    _extract_quotes,
    _parse_exchange_turns,
    _parse_section,
    _split_theme_body,
    is_live_digest,
    parse_bilingual,
)
import topic_pages
from famous_quotes import scan_body_famous, tag_quotes
from keyword_normalize import (
    aliases_for_js,
    keyword_matches,
    normalize_keywords,
)
from transcript_view import (
    map_digest_evidence,
    enrich_transcript_with_themes,
    has_backfill_transcript,
    load_transcript,
    youtube_id_for_digest,
)

app = Flask(__name__)


@app.template_filter("day")
def _day(s) -> str:
    """2026-12-18 → 18 Dec 2026."""
    d = _parse_item_date(str(s or ""))
    return f"{d.day} {d:%b %Y}" if d else (s or "")


_FORMAT_LABELS = {"meeting": "Meeting", "briefing": "Briefing", "interview": "Interview",
                  "qa": "Q&A", "direct_line": "Direct Line"}


def _add_who_and_format(fm: dict, rel: str) -> None:
    """Speaker and type of event for the line under a summary title."""
    item = next((i for i in _load_index() if i["rel"] == rel), None)
    if not item:
        return
    label = next((name for key, name in SPEAKER_LABELS if item["category"].startswith(key)), "")
    fm["who"] = fm.get("speaker_line") or label
    fm["format_label"] = _FORMAT_LABELS.get(item["format"], "") + (
        f", {item['counterpart']}" if item["counterpart"] else "")


DIGESTS_DIR = Path(__file__).parent / "digests"
_OFFICIAL_SOURCES_PATH = Path(__file__).parent / "official_sources.json"


@lru_cache(maxsize=1)
def _official_by_youtube() -> dict[str, str]:
    """YouTube id → official kremlin.ru/mid.ru URL. Only quote-verified rows."""
    if not _OFFICIAL_SOURCES_PATH.is_file():
        return {}
    data = json.loads(_OFFICIAL_SOURCES_PATH.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in data.items() if k and v}


def official_url_for_digest(fm: dict, rel: str = "") -> str:
    """Official page when known. Does not replace the YouTube `source` field."""
    for key in ("official", "official_url"):
        val = (fm.get(key) or "").strip()
        if val.startswith("http"):
            return val
    vid = youtube_id_for_digest(fm.get("source", ""), rel)
    if vid:
        return _official_by_youtube().get(vid, "")
    return ""


def _fm_with_official(fm: dict, rel: str) -> dict:
    out = dict(fm)
    official = official_url_for_digest(out, rel)
    if official:
        out["official"] = official
    out["pair_links"] = _pair_links(out.get("pair", ""))
    return out


_SPEAKER_HEADER = re.compile(r'^\*\*Speaker:\*\*\s*(.+?)\s*$', re.M)


def _speaker_line(fm: dict, body: str) -> str:
    """Who speaks in the digest: `speakers:` frontmatter, else the body's
    **Speaker:** header. Parenthetical job titles are dropped; Unknown is not shown."""
    s = (fm.get("speakers") or "").strip().strip('"')
    if not s:
        m = _SPEAKER_HEADER.search(body or "")
        s = m.group(1) if m else ""
    s = re.sub(r"\s*\([^)]*\)", "", s).strip(" ;,")
    return "" if not s or s.lower().startswith("unknown") else s


def _pair_links(pair: str) -> list[dict]:
    """`pair:` frontmatter (comma-separated digest rels) → links to the same event's
    other version: the video digest of an article, or the article of a video."""
    links = []
    base = DIGESTS_DIR.resolve()
    for rel in (r.strip() for r in (pair or "").split(",")):
        if not rel:
            continue
        f = (DIGESTS_DIR / rel).resolve()
        if not f.is_relative_to(base) or not f.is_file():
            continue
        other, _ = _parse_fm(f.read_text(encoding="utf-8"))
        kind = "Video version" if (other.get("type") or "").strip('"') == "video" else "Article version"
        links.append({"id": digest_public_id(rel), "label": kind})
    return links



def digest_public_id(rel: str) -> str:
    """Short opaque id for URLs (no date/path/title leak). Stable for a given rel."""
    return hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10]


def _safe_digest_path(rel: str) -> Path:
    """Resolve a user-supplied digest path, refusing anything that escapes
    DIGESTS_DIR (path traversal via ../ in <path:rel>). 404 on escape/missing."""
    base = DIGESTS_DIR.resolve()
    f = (DIGESTS_DIR / rel).resolve()
    try:
        f.relative_to(base)
    except ValueError:
        abort(404)
    if not f.is_file():
        abort(404)
    return f


@lru_cache(maxsize=1)
def _id_to_rel_map() -> dict[str, str]:
    """public id → filesystem rel. Invalidated when index is rebuilt (process restart / cache clear)."""
    return {digest_public_id(it["rel"]): it["rel"] for it in _load_index()}


def _rel_from_public_id(pid: str) -> str:
    if not pid or not re.fullmatch(r"[0-9a-f]{10}", pid):
        abort(404)
    rel = _id_to_rel_map().get(pid)
    if not rel:
        # rebuild once in case cache is stale mid-session
        _id_to_rel_map.cache_clear()
        rel = _id_to_rel_map().get(pid)
    if not rel:
        abort(404)
    return rel


def _parse_fm(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("---", 3)
    if end == -1:
        return {}, text
    fm: dict = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            fm[k.strip()] = v.strip().strip('"')
    return fm, text[end + 3:].strip()


# ---- structured theme parsing for the 3-column parallel-text layout ----


def parse_themes(body: str):
    """Structure a digest into themes for the parallel-text layout, or None
    (roundups / odd formats / unaligned EN-RU numbering) so the caller falls
    back to parse_language_sections or raw markdown. Pairing by theme number is
    only done when both sections use exactly the same numbers."""
    m = _RU_SECTION.search(body)
    en = _parse_section(body[:m.start()] if m else body, _EN_THEME)
    ru = _parse_section(body[m.start():] if m else "", _RU_THEME)
    if not en or (ru and set(en) != set(ru)):
        return None
    themes = []
    for n in sorted(en):
        title_en, en_block = en[n]
        summary_en, exchange_en, qregion = _split_theme_body(en_block)
        title_ru, summary_ru, exchange_ru = "", "", ""
        if n in ru:
            title_ru, ru_block = ru[n]
            summary_ru, exchange_ru, _ = _split_theme_body(ru_block)
        turns_en = _parse_exchange_turns(exchange_en)
        turns_ru = _parse_exchange_turns(exchange_ru)
        has_en = bool(turns_en or (exchange_en or "").strip())
        has_ru = bool(turns_ru or (exchange_ru or "").strip())
        if has_en and has_ru:
            exchange_mode = "both"
        elif has_en:
            exchange_mode = "en_only"
        elif has_ru:
            exchange_mode = "ru_only"
        else:
            exchange_mode = "none"
        themes.append({
            "n": n,
            "title_en": title_en,
            "title_ru": title_ru,
            "summary_en": summary_en,
            "summary_ru": summary_ru,
            "exchange_en": exchange_en,
            "exchange_ru": exchange_ru,
            "exchange_turns_en": turns_en,
            "exchange_turns_ru": turns_ru,
            "exchange_mode": exchange_mode,
            "quotes": tag_quotes(_extract_quotes(qregion)),
        })
    return themes


def parse_language_sections(body: str):
    """Russian and English themes as two separate lists, for digests whose
    theme numbering differs between languages (parse_themes returns None).

    Nothing is juxtaposed across languages here, so no correspondence is
    implied. Returns None unless both sections have themes."""
    sections = parse_bilingual(body)
    if not sections["en"] or not sections["ru"]:
        return None
    ru = [
        {
            "n": n,
            "title": t["title"],
            "summary": t["summary"],
            "exchange_turns": t["exchange_turns"],
            "quotes": t["ru_quotes"],
        }
        for n, t in sorted(sections["ru"].items())
    ]
    en = [
        {
            "n": n,
            "title_en": t["title"],
            "summary_en": t["summary"],
            "exchange_turns": t["exchange_turns"],
            "quotes": tag_quotes([p for p in t["quote_pairs"] if p["en"]]),
        }
        for n, t in sorted(sections["en"].items())
    ]
    return {"ru": ru, "en": en}




def _extract_topics_from_body(body: str) -> list[str]:
    topics = []
    for m in re.finditer(r'^##\s+Key Theme \d+:\s*(.+)$', body, re.MULTILINE):
        topic = m.group(1).strip()
        topic = re.split(r'\s*[—–]\s*', topic)[0].strip().rstrip(':')
        if topic and len(topic) < 80:
            topics.append(topic)
    return topics


def _mostly_latin(s: str) -> bool:
    """True if s has Latin letters and is not predominantly Cyrillic."""
    if not s or not s.strip():
        return False
    lat = len(re.findall(r"[A-Za-z]", s))
    cyr = len(re.findall(r"[А-Яа-яЁё]", s))
    return lat > 0 and lat >= cyr


# Leading YouTube-style noise in list titles: an emoji run (with variation
# selectors, ZWJ, keycaps, tag chars) or a #hashtag in any script, each with a
# trailing separator, e.g. "🔴#ПрямойЭфир: Совместная пресс-конференция…".
_EMOJI_CHARS = (
    "\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF"
    "\u203C\u2049\uFE0E\uFE0F\u200D\u20E3\U000E0020-\U000E007F"
)
_LEADING_NOISE = re.compile(rf"^\s*(?:[{_EMOJI_CHARS}]+|#\w+)[\s:|\-—–]*")


def _clean_list_title(s: str) -> str:
    """Strip emoji and hashtag tokens from the start of a list title only.

    Hashtags later in the title stay. Returns ``s`` unchanged when nothing
    would remain (e.g. a title that is just "#Kremlin").
    """
    out = s or ""
    while m := _LEADING_NOISE.match(out):
        out = out[m.end():]
    return out if out.strip() else s


# The row's speaker label already names the person, so list rows drop that
# speaker's office-and-name phrase (genitive) from the RU title (plan #3).
_SPEAKER_NAME_IN_TITLE = {
    "lavrov": r"(?:Министра\s+иностранных\s+дел\s+(?:Российской\s+Федерации|России)\s+)?С\.\s?(?:В\.\s?)?Лаврова",
    "zakharova": r"(?:официального\s+представителя\s+МИД\s+России\s+)?М\.\s?(?:В\.\s?)?Захаровой",
}


def _list_title_ru(title: str, category: str) -> str:
    """RU title for list rows without the row speaker's office and name.

    "Интервью Министра иностранных дел Российской Федерации С.В.Лаврова для …"
    → "Интервью для …". Joint titles ("… С.Лаврова и …") and titles that would
    shrink to one word stay whole. The digest page and search keep the full title.
    """
    name = next((rx for key, rx in _SPEAKER_NAME_IN_TITLE.items() if (category or "").startswith(key)), None)
    if not name or not title:
        return title
    out = re.sub(rf"(?<=\S)\s+{name}(?![\w.])(?!\s+и\s)", "", title, count=1)
    return out if len(out.split()) >= 2 else title


def _extract_title_en(fm: dict, body: str) -> str:
    """English list title: frontmatter → English H1 → first Theme/Key Theme heading.

    Many digests only have `# Analysis (English)` or `# Analysis of <Russian title>`,
    which must not be used as the EN label for the RU/EN toggle.
    """
    te = (fm.get("title_en") or "").strip()
    if te and _mostly_latin(te):
        return te

    for m in re.finditer(r"^#\s+(.+)$", body, re.M):
        raw = m.group(1).strip()
        # bare section markers
        if re.fullmatch(r"Analysis\s*(\(English\))?", raw, re.I):
            continue
        if raw.lower() in ("english", "(english)", "analysis"):
            continue
        # "Analysis of X" / "Analysis: X"
        stripped = re.sub(
            r"^Analysis(?:\s+of(?:\s+the)?\s+|[\s:\-—–]+)",
            "",
            raw,
            count=1,
            flags=re.I,
        ).strip()
        cand = stripped if stripped and stripped != raw else raw
        if re.fullmatch(r"\(English\)", cand, re.I):
            continue
        if _mostly_latin(cand):
            return cand

    # First English theme heading (Theme N / Key Theme N)
    m = re.search(
        r"^##\s+(?:Key\s+)?Theme\s+\d+\s*:\s*(.+)$",
        body,
        re.M | re.I,
    )
    if m:
        cand = m.group(1).strip()
        # drop trailing em-dash subtitles noise only if whole string still latin
        if _mostly_latin(cand):
            return cand

    return ""


def _length_bucket(duration: str) -> str:
    """short <10m (doorsteps), medium 10–60m, long ≥1h.

    Empty when no usable duration (articles, missing/zero metadata, free-text
    roundup labels without hours/minutes). Zero timestamps (00:00:00) are not
    treated as short — those digests are usually full briefings with bad meta.
    """
    if not duration:
        return ""
    d = duration.strip()
    if re.fullmatch(r"0+:0+(?::0+)?", d):
        return ""
    if ":" in d and re.search(r"\d", d):
        p = [int(x) for x in d.split(":") if x.isdigit()]
        if len(p) == 3:
            mins = p[0] * 60 + p[1] + p[2] / 60
        elif len(p) == 2:
            mins = p[0] + p[1] / 60
        else:
            mins = 0
        if mins <= 0:
            return ""
    else:
        # text durations like "~4 hours", "1.5 hours", "45 minutes"
        m = re.search(r"([\d.]+)\s*(h|m)", d, re.I)
        if not m:
            return ""
        mins = float(m.group(1)) * 60 if m.group(2).lower() == "h" else float(m.group(1))
    return "long" if mins >= 60 else "medium" if mins >= 10 else "short"


# In-memory index cache. Rebuilding re-reads/re-parses every digest markdown
# (~hundreds of files), so we skip it unless the digests directory actually
# changed — detected by a cheap signature (file count + newest mtime).
_index_cache: dict = {"sig": None, "items": []}


def _digests_signature() -> tuple[int, float]:
    """Cheap change signal for the digests dir: (file count, max mtime)."""
    count = 0
    max_mtime = 0.0
    for f in DIGESTS_DIR.rglob("*.md"):
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        count += 1
        if mtime > max_mtime:
            max_mtime = mtime
    return count, max_mtime


def _load_index() -> list[dict]:
    """Digest index, cached until the digests directory signature changes so the
    full markdown re-parse runs only when files are added/changed/removed."""
    sig = _digests_signature()
    if _index_cache["sig"] != sig:
        _index_cache["items"] = _build_index()
        _index_cache["sig"] = sig
    return _index_cache["items"]


def _build_index() -> list[dict]:
    items = []
    for f in sorted(DIGESTS_DIR.rglob("*.md"), reverse=True):
        # skip archived/superseded copies so they don't show as duplicates
        if not is_live_digest(f):
            continue
        # short editions are paired files, not separate list rows
        if f.name.endswith("_core.md") or f.name.endswith("_mfa_core.md"):
            continue
        try:
            text = f.read_text(encoding="utf-8")
            fm, body = _parse_fm(text)
        except Exception:
            continue
        date = fm.get("date", "").strip()
        title = fm.get("title", f.stem).strip()
        source = fm.get("source", "")

        # English list title for RU/EN toggle (see _extract_title_en)
        title_en = _extract_title_en(fm, body)
        display_title = title_en or title

        if "mid.ru" in source:
            slug = "midru"
        elif "kremlin.ru" in source:
            slug = "kremlin"
        else:
            slug = "yt"

        # topics: from frontmatter if present, else extract from body
        topics_raw = fm.get("topics", "")
        topics = [t.strip() for t in topics_raw.split(",") if t.strip()] if topics_raw else _extract_topics_from_body(body)

        keywords_raw = fm.get("keywords", "")
        raw_keywords = [k.strip() for k in keywords_raw.split(",") if k.strip()]
        # union per-theme keyword lines from the body so theme tags stay filterable
        for m in re.finditer(r'\*\*Keywords:\*\*\s*(.+)', body):
            for k in (s.strip() for s in m.group(1).split(",")):
                if k and k not in raw_keywords:
                    raw_keywords.append(k)
        # case/acronym merge + drop generic noise tags (see keyword_aliases.json)
        keywords = normalize_keywords(raw_keywords)

        category = fm.get("category", "").strip() or detect_category(title, source)
        # optional plural field lets one digest appear under multiple speaker filters
        categories = [c.strip() for c in fm.get("categories", "").split(",") if c.strip()] or [category]
        short_keywords = [k for k in keywords if len(k) < 28][:4]
        # Zakharova is daily MFA messaging → always Articles, never the YouTube tab
        kind = "article" if category.startswith("zakharova") else ("youtube" if slug == "yt" else "article")
        # Format genre (meeting / briefing / interview / qa / direct_line) — view filter, not speaker
        fmt = fm.get("format", "").strip().lower()
        if fmt not in ("meeting", "briefing", "interview", "qa", "direct_line"):
            fmt = detect_format(title, category, display_title, keywords)
        # Counterpart country/org for Meeting chips (title-first; optional frontmatter)
        counterpart = fm.get("counterpart", "").strip()
        if fmt == "meeting" and not counterpart:
            counterpart = detect_counterpart(title, display_title, keywords)
        if fmt != "meeting":
            counterpart = ""
        # Iconic / famous lines for filter + search (light body scan)
        famous = scan_body_famous(body)
        rel = str(f.relative_to(DIGESTS_DIR))
        items.append({
            "rel": rel,
            "id": digest_public_id(rel),
            "title": _clean_list_title(title),
            "title_en": _clean_list_title(title_en),
            "display_title": _clean_list_title(display_title),
            "list_title": _list_title_ru(_clean_list_title(title), categories[0]),
            "date": date,
            "source": source,
            "official": official_url_for_digest(fm, rel),
            "slug": slug,
            "kind": kind,
            "category": categories[0],
            "categories": categories,
            "format": fmt,
            "counterpart": counterpart,
            "has_famous": bool(famous),
            "famous_labels": list(dict.fromkeys(f["famous_label"] for f in famous)),
            "famous_snippets": [f["ru"][:100] for f in famous[:4]],
            # prefer a Cyrillic fragment so the dashboard lead shows the original
            "famous_top": next((f for f in famous if re.search(r"[А-Яа-яЁё]", f["ru"])),
                               (famous[0] if famous else None)),
            "duration": fm.get("duration", "").strip(),
            "length": _length_bucket(fm.get("duration", "").strip()),
            "topics": topics,
            "keywords": keywords,
            "short_keywords": short_keywords,
        })
    # index rebuilt → refresh id map
    _id_to_rel_map.cache_clear()
    return sorted(items, key=lambda x: x["date"], reverse=True)


# Person / channel tags that dominate filters but are not agenda themes
_HOT_EXCLUDE = frozenset({
    "lavrov", "putin", "zakharova", "mfa", "russia", "russian",
    "moscow", "sergey lavrov", "vladimir putin", "maria zakharova",
})


def _parse_item_date(s: str):
    """Parse YYYY-MM-DD; None if missing/invalid."""
    if not s or len(s) < 10:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def compute_hot_topics(
    items: list[dict],
    *,
    window_days: int = 90,
    limit: int = 8,
    min_count: int = 2,
) -> list[dict]:
    """Rank agenda themes from recent official digests (not all-time cloud).

    Window is anchored to the newest digest date in ``items`` so repeated runs and
    copies match (no wall-clock dependency).

    Returns list of {label, count, rising}.
    """
    if not items:
        return []
    dates = [d for it in items if (d := _parse_item_date(it.get("date") or ""))]
    if not dates:
        return []
    anchor = max(dates)
    recent_lo = anchor - timedelta(days=window_days)
    older_lo = recent_lo - timedelta(days=window_days)

    recent_c: Counter = Counter()
    older_c: Counter = Counter()
    for it in items:
        d = _parse_item_date(it.get("date") or "")
        if not d:
            continue
        kws = it.get("keywords") or []
        if d >= recent_lo:
            recent_c.update(kws)
        elif d >= older_lo:
            older_c.update(kws)

    scored: list[tuple[float, str, int, bool]] = []
    for label, cnt in recent_c.items():
        if cnt < min_count:
            continue
        if label.lower() in _HOT_EXCLUDE:
            continue
        prev = older_c.get(label, 0)
        rising = cnt >= 3 and (cnt / max(1, prev)) >= 1.5
        score = cnt * (1.0 + math.log1p(cnt))
        if rising:
            score *= 1.25
        scored.append((score, label, cnt, rising))

    scored.sort(key=lambda t: (-t[0], -t[2], t[1].lower()))
    return [
        {"label": label, "count": cnt, "rising": rising}
        for _, label, cnt, rising in scored[:limit]
    ]


# Display labels for category prefixes (dashboard chips, quote of note, By voice).
SPEAKER_LABELS = (
    ("putin", "Putin"), ("lavrov", "Lavrov"), ("zakharova", "Zakharova"),
    ("mishustin", "Mishustin"), ("nabiullina", "Nabiullina"), ("medvedev", "Medvedev"),
)


def _render_section(kind: str | None, active_tab: str):
    """kind None = one merged list (videos and articles together)."""
    q = request.args.get("q", "").strip()
    all_items = [i for i in _load_index() if kind is None or i["kind"] == kind]

    # keywords: canonical tags only (aliases already merged in _load_index)
    kw_counter: Counter = Counter()
    topic_counter: Counter = Counter()
    for item in all_items:
        kw_counter.update(item["keywords"])
        topic_counter.update(item["topics"])
    # Common topics, offered as search suggestions
    all_keywords = [(k, c) for k, c in kw_counter.most_common(20) if c >= 3] or kw_counter.most_common(12)
    all_topics = topic_counter.most_common(12)
    hot_topics = compute_hot_topics(all_items)
    recent_digests = all_items[:5]
    # Meeting country chips: only counterparts from digests in this tab
    cp_counter: Counter = Counter(
        i["counterpart"] for i in all_items if i.get("format") == "meeting" and i.get("counterpart")
    )
    meeting_countries = cp_counter.most_common(40)

    # ── Dashboard front-page blocks (whole corpus, independent of search) ──
    # Quote of note: the most recent digest carrying an iconic line.
    featured_quote = None
    for it in all_items:
        ft = it.get("famous_top")
        if not ft or not re.search(r"[А-Яа-яЁё]", ft["ru"]):
            continue
        spk = it["category"]
        spk_label = next(
            (lbl for pre, lbl in SPEAKER_LABELS
             if spk.startswith(pre)), "")
        featured_quote = {
            "ru": ft["ru"], "label": ft["famous_label"], "label_ru": ft["famous_label_ru"],
            "speaker": spk_label, "date": it["date"], "id": it["id"],
            "title": it["display_title"] or it["title"],
        }
        break

    # By voice: speaker quick-entry with counts + latest headline.
    _spk_defs = [("putin", "Putin"), ("lavrov", "Lavrov")]
    if kind is None:
        _spk_defs += [("zakharova", "Zakharova"), ("mishustin", "Mishustin"), ("nabiullina", "Nabiullina"),
                      ("medvedev", "Medvedev")]
    elif kind == "article":
        _spk_defs.append(("zakharova", "Zakharova"))
    else:
        # Off-channel YouTube speakers (government / cbr channels); Medvedev (Kremlin 2008–12, off-channel).
        _spk_defs += [("mishustin", "Mishustin"), ("nabiullina", "Nabiullina"), ("medvedev", "Medvedev")]
    speakers = []
    for key, label in _spk_defs:
        matched = [i for i in all_items if any(c.startswith(key) for c in i["categories"])]
        if not matched:
            continue
        speakers.append({
            "key": key, "label": label, "count": len(matched),
            "latest_title": matched[0]["display_title"] or matched[0]["title"],
            "latest_id": matched[0]["id"], "ru": matched[0]["list_title"], "date": matched[0]["date"],
        })

    # Meetings by country: top counterparts, each linking its latest meeting.
    _by_country: dict = {}
    for i in all_items:
        if i.get("format") == "meeting" and i.get("counterpart"):
            _by_country.setdefault(i["counterpart"], i)  # first seen = latest (desc order)
    top_meetings = sorted(  # equal counts: the more recent meeting wins the last places
        ({"country": c, "count": cp_counter[c], "id": it["id"], "date": it["date"],
          "title": it["display_title"] or it["title"], "ru": it["list_title"]}
         for c, it in _by_country.items()),
        key=lambda m: (m["count"], m["date"]), reverse=True,
    )[:12]
    top_meetings.sort(key=lambda m: m["date"], reverse=True)  # the 12 most frequent, newest first

    # Sidebar cards ship via /digests-index-*.json (thin HTML shell). Keep ?q= for the box.
    groups: dict[str, list] = {}

    return render_template(
        "index.html",
        groups=groups,
        q=q,
        all_topics=all_topics,
        all_keywords=all_keywords,
        hot_topics=hot_topics,
        recent_digests=recent_digests,
        meeting_countries=meeting_countries,
        featured_quote=featured_quote,
        speakers=speakers,
        top_meetings=top_meetings,
        active_tab=active_tab,
        kw_aliases=aliases_for_js(),
    )


# One merged list: Video vs Articles split the same kind of event across two tabs.
# /youtube/ and /articles/ keep serving it so old links work.
@app.route("/")
def index():
    return _render_section(None, "all")


@app.route("/youtube/")
def youtube():
    return _render_section(None, "all")


@app.route("/articles/")
def articles():
    return _render_section(None, "all")


@app.route("/status")
def status():
    items = _load_index()
    state_path = Path(__file__).parent / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    # newest digest by file mtime
    md_files = sorted(DIGESTS_DIR.rglob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
    newest = datetime.fromtimestamp(md_files[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M") if md_files else "?"
    # check if discover.py is actively running (exclude sleeping wrapper that uses -c)
    try:
        ps = subprocess.run(["ps", "aux"], capture_output=True, text=True, check=True, timeout=5).stdout
        running = any("discover.py" in line and " -c " not in line and "grep" not in line
                      for line in ps.splitlines())
    except (OSError, subprocess.SubprocessError):
        running = None
    return jsonify({
        "digests": len(items),
        "newest_digest": newest,
        "last_run": state.get("last_run", "never"),
        "last_run_processed": state.get("last_run_processed", 0),
        "seen_yt": len(state.get("seen", [])),
        "seen_urls": len(state.get("seen_urls", [])),
        "pipeline_running": running,
        "checked": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


_topic_cache: dict = {"sig": None, "defs": {}, "views": {}}


def _topic_digest(item: dict):
    fm, body = _parse_fm((DIGESTS_DIR / item["rel"]).read_text(encoding="utf-8"))
    return parse_themes(body), _speaker_line(fm, body)


def _topic_views() -> tuple[dict, dict]:
    """Topic definitions and their built pages; rebuilt when digests or topics/*.yaml change."""
    items = _load_index()
    defs_sig = tuple((f.name, f.stat().st_mtime) for f in sorted(topic_pages.TOPICS_DIR.glob("*.yaml")))
    sig = (_index_cache["sig"], defs_sig)
    if _topic_cache["sig"] != sig:
        defs = topic_pages.load_defs()
        parsed: dict = {}  # each digest is parsed once for all topics

        def digest_for(item: dict):
            if item["id"] not in parsed:
                parsed[item["id"]] = _topic_digest(item)
            return parsed[item["id"]]

        _topic_cache["defs"] = defs
        _topic_cache["views"] = {s: topic_pages.build_topic(d, items, digest_for) for s, d in defs.items()}
        _topic_cache["sig"] = sig
    return _topic_cache["defs"], _topic_cache["views"]


@app.route("/topics/")
def topics_hub():
    defs, views = _topic_views()
    return render_template("topics_hub.html", topics=topic_pages.hub(defs, views))


@app.route("/topics/<slug>/")
def topic_page(slug: str):
    _, views = _topic_views()
    view = views.get(slug)
    if not view or not view["n_themes"]:
        abort(404)
    return render_template("topic.html", t=view)


# Tags/attributes the digest layout relies on (headings, lists, links, emphasis,
# code, tables, paragraphs). Digest bodies are model-generated markdown, so the
# rendered HTML is sanitized before serving to strip scripts/handlers/raw HTML.
_ALLOWED_TAGS = [
    "p", "br", "hr", "blockquote", "pre", "code",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "strong", "em", "b", "i", "u", "s", "sub", "sup", "span", "div",
    "a", "table", "thead", "tbody", "tr", "th", "td",
]
_ALLOWED_ATTRS = {"a": ["href", "title", "rel"], "*": ["class"]}


def _render_markdown(body: str) -> str:
    """Markdown → sanitized HTML safe to embed in the digest templates."""
    raw = md_lib.markdown(body, extensions=["tables", "fenced_code", "nl2br"])
    return bleach.clean(
        raw,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRS,
        protocols=["http", "https", "mailto"],
        strip=True,
    )


def _transcript_for_digest(parsed, themes, sections=None):
    """Evidence-mapped, theme-enriched transcript for digest/content views."""
    if not parsed:
        return None
    map_digest_evidence(parsed, themes)
    for language_themes in (sections or {}).values():
        map_digest_evidence(parsed, language_themes)
    return enrich_transcript_with_themes(parsed, themes or (sections or {}).get("en") or [])


def _render_digest_page(rel: str):
    f = _safe_digest_path(rel)
    text = f.read_text(encoding="utf-8")
    fm, body = _parse_fm(text)
    fm = _fm_with_official(fm, rel)
    fm["speaker_line"] = _speaker_line(fm, body)
    _add_who_and_format(fm, rel)
    themes = parse_themes(body)
    sections = None if themes else parse_language_sections(body)
    parsed = load_transcript(fm.get("source", ""), rel)
    transcript = _transcript_for_digest(parsed, themes, sections)
    html = _render_markdown(body)
    pid = digest_public_id(rel)
    return render_template(
        "digest.html", fm=fm, html=html, themes=themes, sections=sections,
        rel=rel, id=pid,
        has_transcript=bool(transcript),
        transcript=transcript,
    )


def _render_content_fragment(rel: str):
    f = _safe_digest_path(rel)
    text = f.read_text(encoding="utf-8")
    fm, body = _parse_fm(text)
    fm = _fm_with_official(fm, rel)
    fm["speaker_line"] = _speaker_line(fm, body)
    _add_who_and_format(fm, rel)
    themes = parse_themes(body)
    sections = None if themes else parse_language_sections(body)
    parsed = load_transcript(fm.get("source", ""), rel)
    transcript = _transcript_for_digest(parsed, themes, sections)
    html = _render_markdown(body)
    raw_kw = [k.strip() for k in fm.get("keywords", "").split(",") if k.strip()]
    keywords = normalize_keywords(raw_kw)[:8]
    pid = digest_public_id(rel)
    return render_template(
        "content.html",
        fm=fm, html=html, themes=themes, sections=sections, keywords=keywords,
        id=pid,
        has_transcript=bool(transcript),
        transcript=transcript,
    )


def _render_transcript_page(rel: str):
    f = _safe_digest_path(rel)
    text = f.read_text(encoding="utf-8")
    fm, body = _parse_fm(text)
    source = fm.get("source", "")
    parsed = load_transcript(source, rel)
    if not parsed:
        abort(404)
    themes = parse_themes(body) or (parse_language_sections(body) or {}).get("en", [])
    parsed = enrich_transcript_with_themes(parsed, themes)
    title = (fm.get("title_en") or fm.get("title") or "Transcript").strip()
    en_mode = parsed.get("en_mode") or ("stenogram" if parsed.get("has_en") else "none")
    return render_template(
        "transcript.html",
        title=title,
        date=fm.get("date", ""),
        source=source,
        digest_id=digest_public_id(rel),
        mode=parsed["mode"],
        has_en=parsed.get("has_en", False),
        en_mode=en_mode,
        themes_nav=parsed.get("themes_nav") or [],
        rows=parsed.get("rows") or [],
        video_id=parsed.get("video_id") or youtube_id_for_digest(source, rel),
    )


@app.route("/d/<pid>")
def digest_by_id(pid: str):
    """Short public digest page: /d/a1b2c3d4e5"""
    return _render_digest_page(_rel_from_public_id(pid))


@app.route("/c/<pid>")
def content_by_id(pid: str):
    """Short public content fragment for the SPA: /c/a1b2c3d4e5"""
    return _render_content_fragment(_rel_from_public_id(pid))


@app.route("/t/<pid>")
def transcript_by_id(pid: str):
    """Separate caption/stenogram reading view — does not replace /c or /d."""
    return _render_transcript_page(_rel_from_public_id(pid))


@app.route("/digest/<path:rel>")
def digest(rel: str):
    """Legacy path URL — still works for old roundup links; prefer /d/<id>."""
    return _render_digest_page(rel)


@app.route("/content/<path:rel>")
def content(rel: str):
    """Legacy content path — prefer /c/<id> so the network bar stays short."""
    return _render_content_fragment(rel)


@app.route("/transcript/<path:rel>")
def transcript_legacy(rel: str):
    """Legacy path for transcript view; prefer /t/<id>."""
    return _render_transcript_page(rel)



def _compact_index_item(it: dict) -> dict:
    """List-row payload for the homepage shell (filters + titles, no body)."""
    return {
        "id": it["id"],
        "rel": it["rel"],
        "date": it.get("date") or "",
        "title": it.get("title") or "",
        "title_en": it.get("title_en") or "",
        "display_title": it.get("display_title") or it.get("title_en") or it.get("title") or "",
        **({"list_title": it["list_title"]} if it.get("list_title") and it["list_title"] != it.get("title") else {}),
        "categories": list(it.get("categories") or ([it["category"]] if it.get("category") else [])),
        "category": it.get("category") or "",
        "format": it.get("format") or "",
        "counterpart": it.get("counterpart") or "",
        "has_famous": bool(it.get("has_famous")),
        "famous_labels": list(it.get("famous_labels") or []),
        "famous_snippets": list(it.get("famous_snippets") or []),
        "length": it.get("length") or "",
        "duration": it.get("duration") or "",
        "slug": it.get("slug") or "",
        "kind": it.get("kind") or "",
        "topics": list(it.get("topics") or []),
        "keywords": list(it.get("keywords") or []),
    }


def _digests_index_payload(kind: str | None) -> dict:
    items = [_compact_index_item(i) for i in _load_index() if kind is None or i["kind"] == kind]
    return {"version": 1, "kind": kind or "all", "count": len(items), "items": items}


@app.route("/digests-index.json")
def digests_index_all():
    """Compact list index for the merged homepage (videos and articles together)."""
    return app.response_class(
        json.dumps(_digests_index_payload(None), ensure_ascii=False, separators=(",", ":")),
        mimetype="application/json",
    )


@app.route("/digests-index-youtube.json")
def digests_index_youtube():
    """Compact Video-tab list index — homepage shell fetches this instead of embedding cards."""
    return app.response_class(
        json.dumps(_digests_index_payload("youtube"), ensure_ascii=False, separators=(",", ":")),
        mimetype="application/json",
    )


@app.route("/digests-index-articles.json")
def digests_index_articles():
    """Compact Articles-tab list index — same shape as the YouTube index."""
    return app.response_class(
        json.dumps(_digests_index_payload("article"), ensure_ascii=False, separators=(",", ":")),
        mimetype="application/json",
    )


@app.route("/topics.json")
def topics_json():
    """Precomputed keyword-wiki data (built by build_topics.py). Empty if unbuilt."""
    p = Path(__file__).parent / "topics.json"
    body = p.read_text(encoding="utf-8") if p.exists() else '{"topics":{},"kw_to_slug":{}}'
    return app.response_class(body, mimetype="application/json")


@app.route("/keyword-map.json")
def keyword_map_json():
    """Theme-level keyword occurrence map (build_keyword_map.py). Style A timeline."""
    p = Path(__file__).parent / "keyword-map.json"
    body = (
        p.read_text(encoding="utf-8")
        if p.exists()
        else '{"version":1,"keywords":{},"kw_to_key":{}}'
    )
    return app.response_class(body, mimetype="application/json")


if __name__ == "__main__":
    # Debug is off unless explicitly enabled — never expose the interactive
    # debugger/reloader by default.
    debug = os.environ.get("FLASK_DEBUG") == "1" or os.environ.get("DEBUG") == "1"
    app.run(debug=debug, port=int(os.environ.get("PORT", 5100)), use_reloader=False)
