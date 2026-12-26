import argparse
import base64
import json
import os
import random
import re
import sys
import threading
import time as _time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from analyzer import (
    _build_frontmatter,
    _extract_keywords,
    _extract_topics,
    inject_theme_keywords,
    _load_state,
    _normalize_date_for_frontmatter,
    _safe_filename_fragment,
    _save_state,
    analyze_transcript,
    detect_category,
    get_transcript_text_from_url,
    get_transcript_text_from_youtube,
)

YT_RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
YT_WATCH = "https://www.youtube.com/watch?v={video_id}"
ATOM_NS = "http://www.w3.org/2005/Atom"
YT_NS = "http://www.youtube.com/xml/schemas/2015"
MEDIA_NS = "http://search.yahoo.com/mrss/"

# Sources for official spoken transcripts
# Prefer m.mid.ru (mobile) — often lighter WAF than desktop mid.ru.
MIDRU_TRANSCRIPT_URLS = [
    "https://m.mid.ru/ru/press_service/minister_speeches/",    # Lavrov
    # Zakharova (spokesman/answers, spokesman/briefings) is not digested: the MFA's own
    # Telegram, mid.ru and Instagram already publish good summaries.
]
# Desktop fallbacks if mobile list returns empty
MIDRU_DESKTOP_URLS = [
    "https://mid.ru/ru/press_service/minister_speeches/",
]
TELEGRAM_MID_CHANNEL = "https://t.me/s/MID_Russia"
KREMLIN_DEFAULT = "https://kremlin.ru/events/president/transcripts"

# Content floor (all YouTube channels): skip short clips/doorsteps/news
# segments. A video is kept if it is a bilateral-meeting opener, OR duration ≥
# KREMLIN_MIN_DURATION_MIN, OR transcript ≥ KREMLIN_MIN_TRANSCRIPT_CHARS.
# Bilat openers are exempt as diplomatic signaling.
# The char floor ≈ the 15-min mark for Russian speech (~1k chars/min); duration
# is the exact signal, char is the fallback when yt-dlp omits duration_string.
KREMLIN_MIN_DURATION_MIN = 15
KREMLIN_MIN_TRANSCRIPT_CHARS = 8000
_KREMLIN_BILAT_OPENERS = ("беседа с", "встреча с")
# Every Putin/Lavrov talk is kept at any length, MFA included.
# MFA titles: «С.Лавров и А.Вулин, …», «Переговоры С.Лаврова с …», «Встреча С.Лаврова с …»,
# «Телефонный разговор …». Speeches, interviews and Q&A clips stay under the floor.
_TALK_TITLE_RE = re.compile(
    r"^(?:беседа с|встреча с|с\.\s?лавров и\s|переговоры\b|встреча с\.\s?лаврова\b|телефонный разговор\b)",
    re.I)


def _duration_to_minutes(s: str) -> float | None:
    """Parse a yt-dlp duration_string like '5:32' / '1:23:45' → minutes; None if empty/unparseable."""
    if not s:
        return None
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        return nums[0] * 60 + nums[1] + nums[2] / 60
    if len(nums) == 2:
        return nums[0] + nums[1] / 60
    if len(nums) == 1:
        return nums[0] / 60
    return None


# Off-channels (channels_extra.txt) keep Putin/Lavrov only and reuse the Kremlin
# floor: bilateral opener OR duration >= 15 min OR transcript >= 8000 chars.
# Two YouTube copies of one new speech collapse to the Russian UN upload.
# A copy of an event that already has a mid.ru / MFA / Kremlin digest is not emitted.
# MFA and Kremlin selection are unchanged (this floor still runs for slug kremlin only).
UN_EN_CHANNEL = "UC5O114-PQNYkurlTg6hekZw"       # @unitednations
UN_RU_CHANNEL = "UCO1Sb-zzUPe4RGOT_3NIJyQ"       # Служба новостей ООН
_OFFICIAL_CHANNEL_IDS = {
    "UCrVo0BXjIUlZ-YylYF8oNxg",  # MFA
    "UCZkiUDyOBtkaTWGRfGnKaHw",  # Kremlin
}
_OFFICIAL_SLUGS = {"mfa", "kremlin"}
_YT_COPY_SECONDS = 180  # same recording, different upload trim
_ANCHOR_GROUPS = (
    ("general_debate", (
        "general debate",
        "генассамбле",
        "general assembly",
        "генеральной ассамблеи",
        "генеральная ассамблея",
    )),
    ("presser", (
        "press conference",
        "пресс-конферен",
        "пресс конферен",
    )),
    ("valdai", ("valdai", "валдай")),
)


def content_floor_reason(title: str, duration: str, text: str) -> str | None:
    """None if the item clears the floor. Talks (Kremlin «Беседа с» / «Встреча с», MFA «С.Лавров и …» etc.) pass.
    Otherwise fail when duration is under 15 min (or unknown) AND transcript < 8000 chars.
    """
    if _TALK_TITLE_RE.match((title or "").strip()):
        return None
    mins = _duration_to_minutes(duration or "")
    chars = len(text or "")
    if (mins is None or mins < KREMLIN_MIN_DURATION_MIN) and chars < KREMLIN_MIN_TRANSCRIPT_CHARS:
        shown = f"{mins:.0f}m" if mins is not None else "?m"
        return f"too short: {shown}, {chars:,} chars"
    return None


# Zakharova is not digested at all, video or mid.ru text. The MFA's
# own Telegram, mid.ru and Instagram already publish good summaries of her briefings.
SKIPPED_CATEGORIES = {"zakharova_briefing"}


def skipped_category(category: str) -> bool:
    return category in SKIPPED_CATEGORIES


def is_waf_block(title: str, text: str) -> bool:
    """mid.ru's WAF answers with a 'Request Rejected' page. It is a fetch failure,
    not a short article, so the URL must stay unseen and be retried."""
    blob = f"{title or ''}\n{text or ''}"
    return "Request Rejected" in blob or "support id" in blob.lower()


def floor_applies(slug: str, off_slugs: set[str]) -> bool:
    """Every channel gets the floor: Kremlin, MFA, extra and off-channel slugs.
    Kept as a function so a future exemption has one place."""
    return True


# Putin meetings whose Kremlin titles do not name him. Narrow, matched on title or
# feed description, case-insensitive on the stem. "Правительства" must not be
# followed by another government's name (see _names_other_government).
_PUTIN_UNNAMED_MEETING = (
    re.compile(r"\bвстреч[аиуе]\s+(?:президента\s+)?с\s+председател\w*\s+правительства\b", re.I),
    re.compile(r"\bсовещани[еяю]\s+с\s+членами\s+правительства\b", re.I),
    re.compile(r"\bсовещани[еяю]\s+с\s+(?:постоянными\s+)?членами\s+(?:совета\s+безопасности|совбеза)\b", re.I),
)

# Words allowed right after "Правительства" that still mean the Russian one.
_RU_GOV_QUALIFIER = re.compile(r"(?:Российской|России|РФ|Михаил\w*|Мишустин\w*)\b")


def _names_other_government(text: str, end: int) -> bool:
    """True when the capitalised word after "Правительства" names another government
    ("…Правительства Республики Татарстан", "…правительства Индии")."""
    m = re.match(r"\s+([A-ZА-ЯЁ][\w-]*)", text[end:])
    if not m:
        return False
    return not _RU_GOV_QUALIFIER.fullmatch(m.group(1)) and not _RU_GOV_QUALIFIER.match(m.group(1))


def _russian_gov_match(rx: re.Pattern, text: str) -> bool:
    for m in rx.finditer(text):
        if "правительств" in m.group(0).lower() and _names_other_government(text, m.end()):
            continue
        return True
    return False


def putin_unnamed_meeting(title: str, description: str = "") -> bool:
    text = f"{title or ''}\n{description or ''}"
    return any(_russian_gov_match(rx, text) for rx in _PUTIN_UNNAMED_MEETING)


# Per-channel extra speakers (off-channels only). Floors (content_floor_reason)
# still apply to anything kept here.
_MISHUSTIN_KEEP = (
    re.compile(r"мишустин\w*", re.I),
    re.compile(r"\b(?:председател\w*|глав\w*)\s+правительства\b", re.I),
    re.compile(r"\bпремьер-министр\w*\s+(?:рф|россии|российской\s+федерации)\b", re.I),
    re.compile(r"\bотч[её]т\w*\s+правительства\s+в\s+государственной\s+думе\b", re.I),
)
# Mentions where Mishustin is not the one speaking.
_MISHUSTIN_PASSING = (
    re.compile(r"\b(?:поручени|указани|распоряжени)\w*\s+(?:михаила\s+)?мишустин\w*", re.I),
    re.compile(r"мишустин\w*\s+не\s+(?:выступ|участв|присутств)\w*", re.I),
)


def _mishustin_category(title: str) -> str:
    t = title or ""
    if any(rx.search(t) for rx in _MISHUSTIN_PASSING):
        return "other"
    for rx in _MISHUSTIN_KEEP:
        if _russian_gov_match(rx, t):
            return "mishustin_briefing"
    return "other"


_NABIULLINA_NAME = (
    re.compile(r"набиуллин\w*", re.I),
    re.compile(r"nabiullina", re.I),
    re.compile(r"\bпредседател\w*\s+банка\s+россии\b", re.I),
    re.compile(r"\bглав\w*\s+(?:цб|банка\s+россии)\b", re.I),
    re.compile(r"\bgovernor\b.*\bbank\s+of\s+russia\b", re.I),
)
# Key-rate items count only as the decision / press-conference / statement.
_KEYRATE = re.compile(r"ключев\w*\s+ставк\w*|key\s+rate|решени\w*\s+совета\s+директоров", re.I)
_KEYRATE_EVENT = re.compile(
    r"пресс-конференц|заявлени|statement|press\s+conference|решени|"
    r"(?:сохранил|снизил|повысил)\w*\s+ключев", re.I)
_EXPLAINER = re.compile(r"объясня|на\s+кот|что\s+такое|^\s*как\b|\?|мультфильм|подкаст", re.I)


def _nabiullina_category(title: str) -> str:
    t = title or ""
    if any(rx.search(t) for rx in _NABIULLINA_NAME):
        return "nabiullina_briefing"
    if _KEYRATE.search(t) and _KEYRATE_EVENT.search(t) and not _EXPLAINER.search(t):
        return "nabiullina_briefing"
    return "other"


OFFCHANNEL_SPEAKER_RULES = {
    "government": _mishustin_category,
    "cbr": _nabiullina_category,
}


def offchannel_category(title: str, url: str = "", slug: str = "", description: str = "") -> str:
    """Putin/Lavrov on any off-channel, then the channel's own speaker rule.

    slug/description default to empty, so mfa/un/un_ru/spief behaviour is the
    base rule plus the narrow unnamed-Putin-meeting patterns.
    """
    cat = _offchannel_base_category(title, url)
    if cat != "other":
        return cat
    if putin_unnamed_meeting(title, description):
        return "putin_briefing"
    rule = OFFCHANNEL_SPEAKER_RULES.get(slug)
    return rule(title) if rule else "other"


def _offchannel_base_category(title: str, url: str = "") -> str:
    """Putin or Lavrov on an off-channel. Zakharova and every other speaker are 'other'.

    Does not pass channel_slug='kremlin' into detect_category, so UN titles are not
    assumed to be Putin. English UN house style ("Russian Federation - Foreign Minister")
    omits the surname; that pattern is recognized here only.
    """
    t = (title or "").lower()
    if "москва. кремль. путин" in t or "moscow. kremlin. putin" in t:
        return "other"
    cat = detect_category(title, url, "")
    if cat.startswith(("lavrov_", "putin_", "medvedev_")):
        return cat
    if any(x in t for x in ("deputy", "заместител")):
        return "other"
    russian_fm = (
        ("foreign minister" in t or "minister for foreign affairs" in t or "minister of foreign affairs" in t)
        and ("russian" in t or "russia" in t)
    )
    if russian_fm:
        return "lavrov_briefing"
    if "president of russia" in t or "russian president" in t or "president of the russian federation" in t:
        return "putin_briefing"
    return "other"


def _speaker_name(category: str) -> str:
    for name in ("putin", "lavrov", "zakharova", "mishustin", "nabiullina", "medvedev"):
        if (category or "").startswith(name + "_") or category == name:
            return name
    return ""


def event_anchors(*texts: str) -> frozenset[str]:
    blob = " ".join(t.lower().replace("ё", "е") for t in texts if t)
    hit = set()
    for name, needles in _ANCHOR_GROUPS:
        if any(n in blob for n in needles):
            hit.add(name)
    return frozenset(hit)


def _parse_iso_date(s: str):
    s = (s or "").strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _durations_close(a: str, b: str, tolerance_sec: float = _YT_COPY_SECONDS) -> bool | None:
    """True/False when both durations parse; None if either is missing."""
    ma = _duration_to_minutes(a or "")
    mb = _duration_to_minutes(b or "")
    if ma is None or mb is None:
        return None
    return abs(ma - mb) * 60 <= tolerance_sec


def _title_tokens(title: str) -> set[str]:
    raw = re.findall(r"[a-zа-я0-9]+", (title or "").lower().replace("ё", "е"))
    stop = {
        "the", "a", "an", "of", "at", "and", "or", "to", "for", "on", "in", "session",
        "на", "и", "по", "о", "от", "для", "из", "за", "к", "ко", "с", "сессии",
    }
    return {t for t in raw if t not in stop and len(t) > 2}


def _title_jaccard(a: str, b: str) -> float:
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def same_text_event(video: dict, digest: dict) -> bool:
    """True when an off-channel video is the same speech as an existing digest.

    Same speaker and date (within a day). Anchor sets must be equal when both
    sides have one, so Lavrov's General Debate statement does not swallow his
    same-day press conference (presser + assembly vs assembly alone).
    """
    v_speaker = _speaker_name(video.get("category") or "")
    d_speaker = _speaker_name(digest.get("category") or "")
    if not d_speaker:
        d_speaker = _speaker_name(offchannel_category(
            " ".join(filter(None, (digest.get("title"), digest.get("title_en")))),
            digest.get("source") or "",
        ))
    if not v_speaker or v_speaker != d_speaker:
        return False
    vd = _parse_iso_date(video.get("date") or "")
    dd = _parse_iso_date(digest.get("date") or "")
    if vd is None or dd is None or abs((vd - dd).days) > 1:
        return False
    vid = video.get("id") or ""
    source = digest.get("source") or ""
    if vid and vid in source:
        return True
    v_anchors = event_anchors(video.get("title") or "")
    d_anchors = event_anchors(
        digest.get("title") or "",
        digest.get("title_en") or "",
        digest.get("file") or "",
    )
    if v_anchors and d_anchors:
        return v_anchors == d_anchors
    return (
        _title_jaccard(video.get("title") or "", digest.get("title") or "") >= 0.45
        or _title_jaccard(video.get("title") or "", digest.get("title_en") or "") >= 0.45
    )


def same_youtube_copy(a: dict, b: dict) -> bool:
    """Two new off-channel uploads of one speech (no text digest yet)."""
    if _speaker_name(a.get("category") or "") != _speaker_name(b.get("category") or ""):
        return False
    if not _speaker_name(a.get("category") or ""):
        return False
    da = _parse_iso_date(a.get("date") or "")
    db = _parse_iso_date(b.get("date") or "")
    if da is None or db is None or abs((da - db).days) > 1:
        return False
    close = _durations_close(a.get("duration") or "", b.get("duration") or "")
    anchors_a = event_anchors(a.get("title") or "")
    anchors_b = event_anchors(b.get("title") or "")
    un_pair = {a.get("channel_id"), b.get("channel_id")} == {UN_EN_CHANNEL, UN_RU_CHANNEL}
    if anchors_a and anchors_b and anchors_a != anchors_b:
        return False
    if close is False:
        return False
    if un_pair and close is True:
        return True
    if anchors_a and anchors_b and anchors_a == anchors_b and close is not False:
        return True
    if close is True and _title_jaccard(a.get("title") or "", b.get("title") or "") >= 0.4:
        return True
    return False


def choose_primary(group: list[dict]) -> dict:
    """RU-primary: Служба новостей ООН wins when that copy qualified."""
    for item in group:
        if item.get("channel_id") == UN_RU_CHANNEL or item.get("slug") == "un_ru":
            return item
    for item in group:
        if re.search(r"[А-Яа-яЁё]", item.get("title") or ""):
            return item
    return group[0]


def select_offchannel_items(items: list[dict], digest_index: list[dict]) -> tuple[list[dict], list[dict]]:
    """Floor, then drop events already digested, then collapse YouTube copies.

    `items` are already limited to Putin/Lavrov. Returns (emit, skipped).
    Skipped rows carry skipReason: floor | existing_digest | ru_primary_duplicate.
    """
    kept: list[dict] = []
    skipped: list[dict] = []
    for it in items:
        reason = content_floor_reason(it.get("title") or "", it.get("duration") or "", it.get("text") or "")
        if reason:
            skipped.append({**it, "skipReason": "floor", "detail": reason})
            continue
        hit = next((d for d in digest_index if same_text_event(it, d)), None)
        if hit:
            skipped.append({
                **it,
                "skipReason": "existing_digest",
                "detail": hit.get("path") or hit.get("file") or "",
            })
            continue
        kept.append(it)
    groups: list[list[dict]] = []
    for it in kept:
        placed = False
        for group in groups:
            if any(same_youtube_copy(it, member) for member in group):
                group.append(it)
                placed = True
                break
        if not placed:
            groups.append([it])
    emit: list[dict] = []
    for group in groups:
        primary = choose_primary(group)
        emit.append(primary)
        for other in group:
            if other is primary:
                continue
            skipped.append({
                **other,
                "skipReason": "ru_primary_duplicate",
                "detail": primary.get("url") or "",
            })
    return emit, skipped


def _fm_field(fm: str, name: str) -> str:
    m = re.search(rf"(?m)^{re.escape(name)}:\s*(.*)$", fm)
    if not m:
        return ""
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        val = val[1:-1].replace('\\"', '"')
    return val


# Talks that were found and passed every filter, but got no digest because READOUT_MODEL
# is not set or the model failed. Without this list they are retried silently each run and nobody
# sees them.
PENDING_JSON = Path("logs/pending.json")
PENDING_MD = Path("logs/pending.md")
_PENDING: list[dict] = []
_PENDING_LOCK = threading.Lock()


def note_pending(error: BaseException, data: dict | None, *, url: str, category: str, slug: str) -> None:
    """Remember an item whose only failure was the missing digest model."""
    from analyzer import DigestEngineUnavailable

    if not isinstance(error, DigestEngineUnavailable):
        return
    data = data or {}
    with _PENDING_LOCK:
        _PENDING.append({
            "url": url,
            "title": data.get("title") or "",
            "date": _normalize_date_for_frontmatter(data.get("date") or "")[:10],
            "category": category,
            "slug": slug,
            "duration": data.get("duration") or "",
            "chars": len(data.get("text") or ""),
        })


def write_pending(new_items: list[dict], digest_index: list[dict], *,
                  json_path: Path = PENDING_JSON, md_path: Path = PENDING_MD) -> list[dict]:
    """Merge this run's pending items into the shared list and rewrite the Markdown view.

    Several discover runs (MFA, Putin) share one file, so entries are merged by URL.
    An entry leaves the list once a digest with that source exists.
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        rows = {r["url"]: r for r in json.loads(json_path.read_text(encoding="utf-8"))}
    except (OSError, ValueError, KeyError, TypeError):
        rows = {}
    for it in new_items:
        prev = rows.get(it["url"], {})
        rows[it["url"]] = {**prev, **it, "first_seen": prev.get("first_seen") or now, "last_seen": now}
    digested = {d.get("source") for d in digest_index if d.get("source")}
    rows = {u: r for u, r in rows.items() if u not in digested}
    out = sorted(rows.values(), key=lambda r: (r.get("date") or "", r["url"]), reverse=True)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    lines = [
        "# Found, waiting for a digest",
        "",
        f"Updated {now}. Talks that passed every discover filter but have no digest, because",
        "READOUT_MODEL is not set or the model failed. An item leaves this list once a digest with its source exists.",
        "",
        "| Date | Category | Length | Title | Link | First seen |",
        "|---|---|---|---|---|---|",
    ]
    for r in out:
        size = r.get("duration") or f"{r.get('chars', 0):,} chars"
        title = (r.get("title") or "").replace("|", "/")
        lines.append(f"| {r.get('date') or '?'} | {r.get('category') or ''} | {size} | {title} | {r['url']} | {r.get('first_seen', '')} |")
    if not out:
        lines.append("| — | — | — | Nothing waiting | — | — |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def load_digest_index(digest_root: Path) -> list[dict]:
    """Frontmatter of existing digests, used to suppress a second copy of the same speech."""
    rows: list[dict] = []
    if not digest_root.is_dir():
        return rows
    for path in sorted(digest_root.glob("*/*.md")):
        if "_replaced" in path.name:
            continue
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:5000]
        except OSError:
            continue
        if not head.startswith("---"):
            continue
        end = head.find("\n---", 3)
        fm = head[3:end] if end != -1 else head
        rows.append({
            "path": f"digests/{path.parent.name}/{path.name}",
            "file": path.name,
            "title": _fm_field(fm, "title"),
            "title_en": _fm_field(fm, "title_en"),
            "date": (_fm_field(fm, "date") or "")[:10],
            "category": _fm_field(fm, "category"),
            "source": _fm_field(fm, "source"),
            "duration": _fm_field(fm, "duration"),
        })
    return rows


def resolve_channels(channels_file: str) -> tuple[list[tuple[str, str]], set[str]]:
    """Channels to poll, plus the off-channel slug set.

    channels_extra.txt is merged only into the default channels.txt run.
    A channels_putin.txt (or any other) run is left alone. Official MFA and
    Kremlin ids are never added or replaced from the extra file.
    """
    path = Path(channels_file)
    channels = parse_channels(str(path))
    if path.name == "channels_extra.txt":
        off = {slug for _, slug in channels if slug not in _OFFICIAL_SLUGS}
        return channels, off
    if path.name != "channels.txt":
        return channels, set()
    extra_file = path.with_name("channels_extra.txt")
    if not extra_file.is_file():
        return channels, set()
    have = {cid for cid, _ in channels}
    off: set[str] = set()
    for cid, slug in parse_channels(str(extra_file)):
        if slug in _OFFICIAL_SLUGS or cid in _OFFICIAL_CHANNEL_IDS:
            continue
        off.add(slug)
        if cid not in have:
            channels.append((cid, slug))
            have.add(cid)
    return channels, off


def _solve_midru_captcha(page) -> bool:
    """Detect and auto-solve mid.ru bot-check CAPTCHA via 2captcha. Returns True if solved."""
    try:
        html = page.content()
    except Exception:
        return False
    if "human visitor" not in html and "support ID" not in html:
        return False

    api_key = os.environ.get("TWOCAPTCHA_API_KEY", "")
    if not api_key:
        print("   🔐 CAPTCHA detected — set TWOCAPTCHA_API_KEY for auto-solve; waiting 8s…")
        _time.sleep(8)
        return False

    try:
        from twocaptcha import TwoCaptcha
        solver = TwoCaptcha(api_key)
        img_el = page.query_selector("form img, img[src*='captcha'], img[alt*='captcha'], .captcha img, #captcha img")
        if not img_el:
            print("   🔐 CAPTCHA page — no image element found; waiting 60s for manual…")
            _time.sleep(60)
            return False
        img_b64 = base64.b64encode(img_el.screenshot()).decode()
        print("   🔐 CAPTCHA detected — sending to 2captcha…")
        result = solver.normal(img_b64)
        code = result["code"].strip()
        print(f"   🔐 Answer: {code}")
        inp = page.query_selector("input[type='text'], input[name*='answer'], input[name*='captcha'], input[name*='code']")
        if inp:
            inp.fill(code)
            btn = page.query_selector("input[type='submit'], button[type='submit']")
            if btn:
                btn.click()
            else:
                page.keyboard.press("Enter")
            _time.sleep(8)
            return True
    except Exception as e:
        print(f"   ⚠️  2captcha error: {e}; waiting 60s for manual…")
        _time.sleep(60)
    return False


def _human_behavior(page):
    """Scroll and pause like a human reader to avoid WAF bot detection."""
    try:
        page.evaluate("window.scrollTo({top: document.body.scrollHeight * 0.4, behavior: 'smooth'})")
        _time.sleep(random.uniform(2, 5))
        page.evaluate("window.scrollTo({top: document.body.scrollHeight * 0.8, behavior: 'smooth'})")
        _time.sleep(random.uniform(2, 4))
        page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
        _time.sleep(random.uniform(1, 3))
    except Exception:
        pass


def parse_channels(path: str) -> list[tuple[str, str]]:
    channels = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        slug = parts[1] if len(parts) > 1 else parts[0][:8]
        channels.append((parts[0], slug))
    return channels


RSS_ATTEMPTS = 4
RSS_BACKOFF_BASE = 1.0   # seconds; delays ~1, 2, 4 (+ jitter), capped
RSS_BACKOFF_CAP = 8.0


class FeedFetchError(RuntimeError):
    pass


def _retryable_status(code: int) -> bool:
    return code == 404 or 500 <= code < 600


def get_with_retries(url: str, *, get=None, attempts: int = RSS_ATTEMPTS,
                     base: float = RSS_BACKOFF_BASE, cap: float = RSS_BACKOFF_CAP,
                     sleep=_time.sleep, rand=random.random, log=print):
    """GET with bounded retries on 404/5xx and connection errors.

    Exponential backoff with full jitter: delay = min(cap, base*2**i) * (0.5 + rand()/2).
    At most `attempts` calls; raises FeedFetchError after the last one.
    """
    get = get or requests.get
    attempts = max(1, int(attempts))
    last = ""
    for i in range(attempts):
        try:
            r = get(url, timeout=30)
        except (requests.ConnectionError, requests.Timeout) as e:
            last = f"{type(e).__name__}: {e}"
        else:
            code = getattr(r, "status_code", 200)
            if not _retryable_status(code):
                r.raise_for_status()
                return r
            last = f"HTTP {code}"
        if i + 1 < attempts:
            delay = min(cap, base * (2 ** i)) * (0.5 + rand() / 2)
            log(f"   ↻ RSS {last} (attempt {i + 1}/{attempts}), retry in {delay:.1f}s")
            sleep(delay)
    log(f"   ❌ RSS gave up after {attempts} attempts: {last}")
    raise FeedFetchError(f"{last} after {attempts} attempts for {url}")


def fetch_rss_entries(channel_id: str, *, get=None, sleep=_time.sleep) -> list[dict]:
    url = YT_RSS.format(channel_id=channel_id)
    r = get_with_retries(url, get=get, sleep=sleep)
    root = ET.fromstring(r.text)
    videos = []
    for entry in root.findall(f"{{{ATOM_NS}}}entry"):
        video_id = entry.findtext(f"{{{YT_NS}}}videoId") or ""
        title = entry.findtext(f"{{{ATOM_NS}}}title") or ""
        published = entry.findtext(f"{{{ATOM_NS}}}published") or ""
        desc = entry.findtext(f"{{{MEDIA_NS}}}group/{{{MEDIA_NS}}}description") or ""
        if video_id:
            videos.append({"id": video_id, "title": title, "date": published[:10], "description": desc})
    return videos


def fetch_rss(channel_id: str) -> list[tuple[str, str, str]]:
    return [(v["id"], v["title"], v["date"]) for v in fetch_rss_entries(channel_id)]


def _midru_article_id(url: str) -> str | None:
    m = re.search(r"/(\d{4,})/?$", url)
    return m.group(1) if m else None


def _is_new_midru_url(url: str, seen_urls: set, seen_ids: set) -> bool:
    """Return True if url hasn't been seen by exact URL or by article ID."""
    if url in seen_urls:
        return False
    aid = _midru_article_id(url)
    return aid is None or aid not in seen_ids


def _normalize_mid_url(href: str) -> str | None:
    """Turn relative/absolute mid.ru href into a canonical m.mid.ru article URL."""
    if not href:
        return None
    href = href.strip()
    if href.startswith("//"):
        href = "https:" + href
    if href.startswith("/"):
        href = "https://m.mid.ru" + href
    if "mid.ru" not in href:
        return None
    path = href.split("?")[0]
    if not re.search(r"/\d{6,}/?$", path):
        return None
    href = path.replace("https://www.mid.ru", "https://m.mid.ru")
    href = href.replace("https://mid.ru", "https://m.mid.ru")
    return href.rstrip("/") + "/"


def _parse_midru_links(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    urls: list[str] = []
    for a in soup.find_all("a", href=True):
        full = _normalize_mid_url(a["href"])
        if full and full not in seen:
            seen.add(full)
            urls.append(full)
    return urls


def fetch_telegram_mid_article_urls(seen_urls: set | None = None, limit: int = 40, *, get=None,
                                    sleep=_time.sleep) -> list[str]:
    """Harvest mid.ru article links from public @MID_Russia (t.me/s/…) preview.

    Not behind the mid.ru WAF. Used when list scrapes return empty / CAPTCHA-loop.
    """
    seen_urls = seen_urls or set()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "ru,en;q=0.8",
    }
    base_get = get or requests.get
    try:
        # Same bounded retry/backoff as RSS (404/5xx/connection errors); 403/429 are not retried.
        r = get_with_retries(
            TELEGRAM_MID_CHANNEL,
            get=lambda url, timeout=30: base_get(url, headers=headers, timeout=timeout),
            sleep=sleep,
        )
        html = r.text
    except Exception as e:
        print(f"   ⚠️  Telegram channel fetch failed: {e}")
        return []

    found: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(
        r"https?://(?:www\.|m\.)?mid\.ru/ru/[^\s\"'<>]+/\d{6,}/?",
        html,
    ):
        full = _normalize_mid_url(m.group(0))
        if full and full not in seen and full not in seen_urls:
            seen.add(full)
            found.append(full)
    print(f"   📡 Telegram @MID_Russia: {len(found)} mid.ru article links")
    return found[:limit]


def _mid_http_headers() -> dict:
    return {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }


def fetch_midru_via_requests(
    list_urls: list[str],
    seen_urls: set,
    max_pages: int = 3,
    start_page: int = 1,
) -> list:
    """WAF-light path: m.mid.ru list + article HTML via plain requests (no browser).

    Desktop mid.ru often returns CAPTCHA shells; mobile host usually returns full HTML.
    """
    try:
        from bs4 import BeautifulSoup as _BS
        from analyzer import (
            _extract_from_soup,
            _extract_youtube_id_from_soup,
            _extract_midru_video_url,
        )
    except ImportError:
        print("   ❌ bs4/analyzer not installed — skipping mid.ru requests path")
        return []

    # Force mobile hosts
    mobile_lists = []
    for u in list_urls:
        u = u.replace("www.mid.ru", "m.mid.ru").replace("://mid.ru", "://m.mid.ru")
        if "m.mid.ru" not in u:
            u = u.replace("https://", "https://m.")
        mobile_lists.append(u)

    session = requests.Session()
    session.headers.update(_mid_http_headers())
    seen_ids = {_midru_article_id(u) for u in seen_urls if _midru_article_id(u)}
    all_new: list[str] = []
    seen_new: set[str] = set()

    print("   📡 m.mid.ru via requests (no browser)…")
    for list_url in mobile_lists:
        for pagen in range(start_page, start_page + max_pages):
            paginated = list_url if pagen == 1 else f"{list_url}?PAGEN_1={pagen}"
            try:
                r = session.get(paginated, timeout=30)
            except Exception as e:
                print(f"      ⚠️  {paginated}: {e}")
                break
            if r.status_code != 200 or len(r.text) < 2000:
                print(f"      ⚠️  {paginated}: HTTP {r.status_code} len={len(r.text)}")
                break
            found = _parse_midru_links(r.text)
            new_here = [
                u
                for u in found
                if _is_new_midru_url(u, seen_urls, seen_ids) and u not in seen_new
            ]
            print(f"      {paginated}: {len(found)} links, {len(new_here)} new")
            all_new.extend(new_here)
            seen_new.update(new_here)
            if not found:
                break
            _time.sleep(random.uniform(0.4, 1.0))

    if not all_new:
        print("   📡 List empty — Telegram seed…")
        for u in fetch_telegram_mid_article_urls(seen_urls, limit=40):
            if _is_new_midru_url(u, seen_urls, seen_ids) and u not in seen_new:
                all_new.append(u)
                seen_new.add(u)

    results = []
    print(f"   {len(all_new)} articles to fetch (requests)")
    for url in all_new:
        try:
            r = session.get(url, timeout=35)
            if r.status_code != 200 or "captcha" in r.text.lower()[:2000]:
                results.append((url, None, RuntimeError(f"HTTP {r.status_code} / captcha")))
                continue
            soup = _BS(r.text, "html.parser")
            title, date, text = _extract_from_soup(soup)
            if len(text) < 500:
                yt_id = _extract_youtube_id_from_soup(soup, r.text)
                mp4_url = None if yt_id else _extract_midru_video_url(soup)
                results.append(
                    (
                        url,
                        {
                            "title": title,
                            "date": date,
                            "text": text,
                            "yt_id": yt_id,
                            "mp4_url": mp4_url,
                        },
                        None,
                    )
                )
            else:
                results.append(
                    (url, {"title": title, "date": date, "text": text}, None)
                )
        except Exception as e:
            results.append((url, None, e))
        _time.sleep(random.uniform(0.3, 0.9))
    return results


def fetch_midru_session(list_urls: list[str] | str, seen_urls: set, max_pages: int = 3, start_page: int = 1) -> list:
    """Fetch mid.ru articles. Prefer m.mid.ru requests; fall back to browser only if needed.

    Returns list of (url, data_dict, error) — browser is CLOSED before returning
    so no LLM analysis happens while the browser is idle.
    """
    if isinstance(list_urls, str):
        list_urls = [list_urls]

    # Fast path — works on this host without CAPTCHA
    results = fetch_midru_via_requests(list_urls, seen_urls, max_pages=max_pages, start_page=start_page)
    ok = sum(1 for _, data, err in results if data and not err)
    if ok > 0 or results:
        print(f"   ✅ requests path: {ok}/{len(results)} articles with body")
        if ok > 0:
            return results
        # results only errors — try browser below

    try:
        from bs4 import BeautifulSoup as _BS
        from analyzer import (_extract_from_soup, _extract_youtube_id_from_soup,
                               _extract_midru_video_url)
    except ImportError:
        print("   ❌ bs4/analyzer not installed — skipping mid.ru")
        return results

    def _open_browser():
        """Try patchright (Chrome, CDP-level stealth) then fall back to invisible_playwright."""
        try:
            from patchright.sync_api import sync_playwright
            p = sync_playwright().start()
            browser = p.chromium.launch(
                channel="chromium",
                headless=False,
                args=["--lang=ru-RU,ru"],
            )
            ctx = browser.new_context(
                locale="ru-RU",
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/136.0.0.0 Safari/537.36"
                ),
            )
            page = ctx.new_page()
            return p, browser, page
        except Exception:
            pass
        try:
            from invisible_playwright import InvisiblePlaywright
            ip = InvisiblePlaywright(headless=False, locale="ru-RU", humanize=False)
            ip.__enter__()
            page = ip.new_page()
            return ip, None, page
        except Exception as e:
            raise RuntimeError(f"No browser driver available: {e}")

    print("   🌐 requests path empty — falling back to browser session…")
    p_ctx, browser_obj, page = None, None, None
    try:
        p_ctx, browser_obj, page = _open_browser()
        print(f"   🌐 Opening m.mid.ru (browser session…)")
        try:
            page.goto("https://m.mid.ru/ru/", timeout=90000, wait_until="domcontentloaded")
        except Exception:
            page.goto("https://mid.ru/ru/", timeout=90000, wait_until="domcontentloaded")
        _time.sleep(random.uniform(8, 14))
        _human_behavior(page)
        _solve_midru_captcha(page)

        seen_ids = {_midru_article_id(u) for u in seen_urls if _midru_article_id(u)}
        all_new: list[str] = []
        seen_new: set[str] = set()
        for list_url in list_urls:
            list_url = list_url.replace("www.mid.ru", "m.mid.ru").replace("://mid.ru", "://m.mid.ru")
            for pagen in range(start_page, start_page + max_pages):
                paginated = list_url if pagen == 1 else f"{list_url}?PAGEN_1={pagen}"
                print(f"   🌐 Checking {paginated}")
                try:
                    page.goto(paginated, timeout=90000, wait_until="domcontentloaded")
                except Exception as e:
                    print(f"      ⚠️  list goto failed: {e}")
                    break
                _time.sleep(random.uniform(6, 12))
                _human_behavior(page)
                _solve_midru_captcha(page)
                found = _parse_midru_links(page.content())
                new_here = [
                    u for u in found
                    if _is_new_midru_url(u, seen_urls, seen_ids) and u not in seen_new
                ]
                print(f"      {len(found)} links, {len(new_here)} new")
                all_new.extend(new_here)
                seen_new.update(new_here)
                if not found:
                    break

        if not all_new:
            for u in fetch_telegram_mid_article_urls(seen_urls, limit=40):
                if _is_new_midru_url(u, seen_urls, seen_ids) and u not in seen_new:
                    all_new.append(u)
                    seen_new.add(u)

        print(f"   {len(all_new)} total new articles to fetch (browser)")
        browser_results = []
        for url in all_new:
            _time.sleep(random.uniform(4, 10))
            try:
                page.goto(url, timeout=90000, wait_until="domcontentloaded")
                _time.sleep(random.uniform(6, 12))
                _human_behavior(page)
                _solve_midru_captcha(page)
                html = page.content()
                soup = _BS(html, "html.parser")
                title, date, text = _extract_from_soup(soup)
                if len(text) < 500:
                    yt_id = _extract_youtube_id_from_soup(soup, html)
                    mp4_url = None if yt_id else _extract_midru_video_url(soup)
                    browser_results.append((url, {
                        "title": title, "date": date, "text": text,
                        "yt_id": yt_id, "mp4_url": mp4_url,
                    }, None))
                else:
                    browser_results.append((url, {
                        "title": title, "date": date, "text": text,
                    }, None))
            except Exception as e:
                browser_results.append((url, None, e))
        return browser_results or results
    except Exception as e:
        print(f"   ❌ mid.ru session error: {e}")
        return results
    finally:
        try:
            if browser_obj is not None:
                browser_obj.close()
            if p_ctx is not None and hasattr(p_ctx, "stop"):
                p_ctx.stop()
            elif p_ctx is not None and hasattr(p_ctx, "__exit__"):
                p_ctx.__exit__(None, None, None)
        except Exception:
            pass


def fetch_kremlinru_articles(list_url: str) -> list[str]:
    """Return list of article URLs from a kremlin.ru transcript/news list page."""
    try:
        from invisible_playwright import InvisiblePlaywright
    except ImportError:
        print("   ❌ invisible_playwright not installed — skipping kremlin.ru")
        return []

    print(f"   🌐 Opening {list_url}")
    try:
        with InvisiblePlaywright(headless=False, locale="ru-RU", humanize=False) as browser:
            page = browser.new_page()
            page.goto(list_url, timeout=120000, wait_until="commit")
            _time.sleep(8)
            html = page.content()
    except Exception as e:
        print(f"   ❌ kremlin.ru fetch error: {e}")
        return []

    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    urls: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if re.search(r"/events/.*?/\d{4,}$", href):
            full = "https://kremlin.ru" + href if href.startswith("/") else href
            if full not in seen:
                seen.add(full)
                urls.append(full)
    return urls


def list_new_youtube(args: argparse.Namespace) -> dict:
    """RSS-only inventory. No transcripts, no digests, no state writes."""
    state = _load_state(args.state_path)
    seen_yt = set(state.get("seen") or [])
    channels, off_slugs = resolve_channels(args.channels_file)
    digest_index = load_digest_index(Path("digests")) if off_slugs else []
    generated = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    feeds = []
    for channel_id, slug in channels:
        feed = {
            "slug": slug,
            "channelId": channel_id,
            "inFeed": 0,
            "newCount": 0,
            "rows": [],
        }
        try:
            entries = fetch_rss_entries(channel_id)
        except Exception as e:
            feed["error"] = str(e)
            feeds.append(feed)
            continue
        feed["inFeed"] = len(entries)
        for ent in entries:
            video_id, title, date = ent["id"], ent["title"], ent["date"]
            url = YT_WATCH.format(video_id=video_id)
            row = {
                "id": video_id,
                "title": title,
                "date": date,
                "url": url,
                "slug": slug,
                "seen": video_id in seen_yt,
                "category": detect_category(title, url, slug),
                "skipReason": None,
            }
            if slug == "kremlin" and not re.search(r"[А-Яа-яЁё]", title):
                row["skipReason"] = "kremlin_en_duplicate"
            elif slug in off_slugs:
                row["category"] = offchannel_category(title, url, slug, ent.get("description", ""))
                if row["category"] == "other":
                    row["skipReason"] = "not_putin_or_lavrov"
                elif any(same_text_event(row, d) for d in digest_index):
                    row["skipReason"] = "existing_digest"
            elif row["category"] == "other":
                row["skipReason"] = "not_target"
            if not row["seen"]:
                feed["newCount"] += 1
            feed["rows"].append(row)
        feeds.append(feed)
    return {
        "generatedAt": generated,
        "channelsFile": args.channels_file,
        "statePath": args.state_path,
        "feeds": feeds,
    }


def save_digest(*, content: str, data: dict, slug: str, args: argparse.Namespace,
                category: str | None = None) -> Path:
    date_str = _normalize_date_for_frontmatter(data.get("date") or "")[:10] or datetime.now().strftime("%Y-%m-%d")
    out_dir = Path("digests") / date_str
    out_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    title_slug = _safe_filename_fragment(data.get("title") or "")
    filename = f"{slug}_{title_slug}_{timestamp}.md"
    dest = out_dir / filename
    topics = _extract_topics(content)
    keywords = _extract_keywords(content)
    content, _ = inject_theme_keywords(content, keywords)  # per-theme keyword chips
    body = _build_frontmatter(data=data, args=args, topics=topics, keywords=keywords,
                              channel_slug=slug, category=category) + content.lstrip()
    # atomic write (temp + os.replace) so a killed cron can't leave a
    # half-written .md that the dashboard would render as a broken digest.
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, dest)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Discover and analyze new MFA content (YouTube RSS + mid.ru)"
    )
    parser.add_argument("--channels-file", default="channels.txt")
    parser.add_argument("--state-path", default="state.json")
    parser.add_argument("--max-transcript-chars", type=int, default=150000)
    parser.add_argument("--content-type", default="video")
    parser.add_argument(
        "--midru-urls",
        default=",".join(MIDRU_TRANSCRIPT_URLS),
        help="Comma-separated mid.ru list pages to poll (transcript sections only)",
    )
    parser.add_argument("--start-page", type=int, default=1,
                        help="First pagination page to scrape (default 1)")
    parser.add_argument("--max-pages", type=int, default=3,
                        help="Max pages to scrape per mid.ru section (default 3 ≈ 30 articles)")
    parser.add_argument("--workers", type=int, default=3,
                        help="Parallel analysis workers (default 3)")
    parser.add_argument("--skip-youtube", action="store_true")
    parser.add_argument("--skip-midru", action="store_true")
    parser.add_argument("--skip-kremlin", action="store_true")
    parser.add_argument(
        "--kremlin-url",
        default=None,
        help="kremlin.ru transcripts page (geo-blocked outside Russia — requires VPN)",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Print new YouTube RSS items as JSON; no transcripts, no digests, no state writes",
    )
    parser.add_argument(
        "--list-out",
        default="",
        help="Write --list-only JSON to this path",
    )
    args = parser.parse_args()

    if args.list_only:
        payload = list_new_youtube(args)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        print(text)
        if args.list_out:
            out = Path(args.list_out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text + "\n", encoding="utf-8")
        return

    state = _load_state(args.state_path)
    seen_yt = set(state.get("seen") or [])
    seen_urls = set(state.get("seen_urls") or [])

    processed = failed = 0

    # ── YouTube ──────────────────────────────────────────────────────────────
    if not args.skip_youtube:
        channels, off_slugs = resolve_channels(args.channels_file)
        if off_slugs:
            print(f"Off-channel sources: {', '.join(sorted(off_slugs))}")
        if not channels:
            print(f"⚠️  No channels in {args.channels_file} — skipping YouTube")
        off_batch: list[dict] = []
        for channel_id, slug in channels:
            print(f"\n🔍 YouTube/{slug} ({channel_id})")
            try:
                entries = fetch_rss_entries(channel_id)
            except Exception as e:
                print(f"   ❌ RSS error (skipped): {e}")
                continue
            videos = [(v["id"], v["title"], v["date"]) for v in entries]
            descs = {v["id"]: v.get("description", "") for v in entries}
            new_videos = [(vid, title, date) for vid, title, date in videos if vid not in seen_yt]
            print(f"   {len(videos)} in feed, {len(new_videos)} new")
            for video_id, title, date in new_videos:
                url = YT_WATCH.format(video_id=video_id)
                # Kremlin channel posts each event twice (RU upload + EN upload, separate
                # IDs). The Russian text is primary, so skip Latin-only titles — they are
                # the English-language duplicates. Keep Cyrillic titles. (An
                # event published only in English is missed; that is rare.)
                if slug == "kremlin" and not re.search(r"[А-Яа-яЁё]", title):
                    print(f"\n⏭️  Skipped (Kremlin EN duplicate): {title[:60]}")
                    seen_yt.add(video_id)
                    state["seen"] = sorted(seen_yt)
                    _save_state(args.state_path, state)
                    continue
                if slug in off_slugs:
                    category = offchannel_category(title, url, slug, descs.get(video_id, ""))
                    if category == "other":
                        print(f"\n⏭️  Skipped (not Putin/Lavrov): {title[:60]}")
                        seen_yt.add(video_id)
                        state["seen"] = sorted(seen_yt)
                        _save_state(args.state_path, state)
                        continue
                    off_batch.append({
                        "id": video_id,
                        "title": title,
                        "date": date,
                        "url": url,
                        "slug": slug,
                        "channel_id": channel_id,
                        "category": category,
                    })
                    continue
                category = detect_category(title, url, slug)
                if category == "other":
                    print(f"\n⏭️  Skipped (not Lavrov/Zakharova/Putin): {title[:60]}")
                    seen_yt.add(video_id)
                    state["seen"] = sorted(seen_yt)
                    _save_state(args.state_path, state)
                    continue
                if skipped_category(category):
                    print(f"\n⏭️  Skipped ({category}; MFA channels already summarise it): {title[:60]}")
                    seen_yt.add(video_id)
                    state["seen"] = sorted(seen_yt)
                    _save_state(args.state_path, state)
                    continue
                print(f"\n🆕 [{category}] {title[:70]}\n   {url}")
                try:
                    data = get_transcript_text_from_youtube(url)
                    # Length floor on every channel (short clips are
                    # left out for MFA too). Off-channel floor runs later, on the batched items.
                    if floor_applies(slug, off_slugs):
                        reason = content_floor_reason(title, data.get("duration") or "", data.get("text") or "")
                        if reason:
                            print(f"   ⏭️  Skipped ({reason}): {title[:60]}")
                            seen_yt.add(video_id)
                            state["seen"] = sorted(seen_yt)
                            _save_state(args.state_path, state)
                            continue
                    print(f"   📄 {len(data['text']):,} chars  🤖 Analyzing…")
                    result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
                    dest = save_digest(content=result, data=data, slug=slug, args=args)
                    print(f"   ✅ {dest}")
                    seen_yt.add(video_id)
                    state["seen"] = sorted(seen_yt)
                    _save_state(args.state_path, state)
                    processed += 1
                except (SystemExit, Exception) as e:
                    print(f"   ⚠️  Skipped {video_id}: {e}")
                    note_pending(e, locals().get("data"), url=url, category=category, slug=slug)
                    failed += 1

        if off_batch:
            digest_index = load_digest_index(Path("digests"))
            qualified: list[dict] = []
            for item in off_batch:
                print(f"\n🆕 [{item['category']}] {item['title'][:70]}\n   {item['url']}")
                try:
                    data = get_transcript_text_from_youtube(item["url"])
                except (SystemExit, Exception) as e:
                    print(f"   ⚠️  Skipped {item['id']}: {e}")
                    failed += 1
                    continue
                item = {
                    **item,
                    "duration": data.get("duration") or "",
                    "text": data.get("text") or "",
                    "data": data,
                }
                qualified.append(item)
            emit, skipped_off = select_offchannel_items(qualified, digest_index)
            for item in skipped_off:
                detail = item.get("detail") or ""
                print(f"   ⏭️  Skipped ({item['skipReason']}{(': ' + detail) if detail else ''}): {item['title'][:60]}")
                seen_yt.add(item["id"])
                state["seen"] = sorted(seen_yt)
                _save_state(args.state_path, state)
            for item in emit:
                data = item["data"]
                try:
                    print(f"   📄 {len(data['text']):,} chars  🤖 Analyzing…\n   {item['url']}")
                    result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
                    dest = save_digest(content=result, data=data, slug=item["slug"], args=args,
                                       category=item["category"])
                    print(f"   ✅ {dest}")
                    seen_yt.add(item["id"])
                    state["seen"] = sorted(seen_yt)
                    _save_state(args.state_path, state)
                    processed += 1
                except (SystemExit, Exception) as e:
                    print(f"   ⚠️  Skipped {item['id']}: {e}")
                    note_pending(e, data, url=item["url"], category=item["category"], slug=item["slug"])
                    failed += 1

    # ── mid.ru ───────────────────────────────────────────────────────────────
    midru_list_urls = [u.strip() for u in args.midru_urls.split(",") if u.strip()]
    if not args.skip_midru and midru_list_urls:
        args.content_type = "speech"
        print(f"\n🔍 mid.ru transcript sections ({len(midru_list_urls)} pages)")

        # Fetch all articles in one browser pass (browser closes before analysis)
        midru_results = fetch_midru_session(midru_list_urls, seen_urls=seen_urls, max_pages=args.max_pages, start_page=args.start_page)

        _state_lock = threading.Lock()
        _counts = {"processed": 0, "failed": 0}

        def _process_midru_item(item):
            url, raw, error = item
            if error:
                print(f"\n🆕 {url}\n   ⚠️  Skipped: {error}")
                with _state_lock:
                    _counts["failed"] += 1
                return

            text = raw.get("text", "")
            title = raw.get("title", "")
            date = raw.get("date", "")
            data = {"title": title, "date": date, "text": text, "url": url,
                    "source_tier": "official_text"}

            if len(text) < 500:
                yt_id = raw.get("yt_id")
                mp4_url = raw.get("mp4_url")
                if yt_id:
                    yt_url = f"https://www.youtube.com/watch?v={yt_id}"
                    print(f"\n🆕 {url}\n   ⚠️  Short text — embedded YouTube: {yt_url}")
                    try:
                        data = get_transcript_text_from_youtube(yt_url)
                        if title and title != "Untitled Transcript":
                            data["title"] = title
                        if date and date != "No date found":
                            data["date"] = date
                        data["url"] = url
                    except Exception as e:
                        print(f"   ⚠️  Skipped: {e}")
                        with _state_lock:
                            _counts["failed"] += 1
                        return
                elif mp4_url:
                    print(f"\n🆕 {url}\n   ⚠️  Short text — mid.ru video: {mp4_url[:80]}")
                    try:
                        from analyzer import _midru_video_transcribe
                        transcript = _midru_video_transcribe(mp4_url, cache_key=url)
                        data = {"title": title, "date": date, "text": transcript, "url": url,
                                "source_tier": "whisper_asr"}
                    except Exception as e:
                        print(f"   ⚠️  Skipped: {e}")
                        with _state_lock:
                            _counts["failed"] += 1
                        return
                elif is_waf_block(title, text):
                    print(f"\n🆕 {url}\n   ⚠️  Skipped: mid.ru WAF block page; will retry")
                    with _state_lock:
                        _counts["failed"] += 1
                    return
                else:
                    cat_check = detect_category(title, url)
                    if cat_check == "other":
                        print(f"\n🆕 {url}\n   ⏭️  Skipped (not target, short): {title[:60]}")
                    else:
                        print(f"\n🆕 {url}\n   ⚠️  Skipped: not enough text ({len(text)} chars)")
                        with _state_lock:
                            _counts["failed"] += 1
                    with _state_lock:
                        seen_urls.add(url)
                        state["seen_urls"] = sorted(seen_urls)
                        _save_state(args.state_path, state)
                    return

            category = detect_category(data["title"], url)
            if category == "other" or skipped_category(category):
                why = "not target" if category == "other" else f"{category}; MFA channels already summarise it"
                print(f"\n🆕 {url}\n   ⏭️  Skipped ({why}): {data['title'][:60]}")
                with _state_lock:
                    seen_urls.add(url)
                    state["seen_urls"] = sorted(seen_urls)
                    _save_state(args.state_path, state)
                return

            print(f"\n🆕 {url}\n   [{category}] 📄 {len(data['text']):,} chars  🤖 Analyzing…")
            try:
                result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
                dest = save_digest(content=result, data=data, slug="midru", args=args)
                print(f"   ✅ {dest}")
                with _state_lock:
                    seen_urls.add(url)
                    state["seen_urls"] = sorted(seen_urls)
                    _save_state(args.state_path, state)
                    _counts["processed"] += 1
            except (SystemExit, Exception) as e:
                print(f"   ⚠️  Analysis failed: {e}")
                note_pending(e, data, url=url, category=category, slug="midru")
                with _state_lock:
                    _counts["failed"] += 1

        workers = getattr(args, "workers", 3)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(_process_midru_item, midru_results))

        processed += _counts["processed"]
        failed += _counts["failed"]

    # ── kremlin.ru ───────────────────────────────────────────────────────────
    # kremlin.ru is geo-blocked outside Russia — pass --kremlin-url explicitly to enable.
    if not args.skip_kremlin and args.kremlin_url:
        args.content_type = "speech"
        print(f"\n🔍 kremlin.ru ({args.kremlin_url})")
        k_urls = fetch_kremlinru_articles(args.kremlin_url)
        new_k_urls = [u for u in k_urls if u not in seen_urls]
        print(f"   {len(k_urls)} articles found, {len(new_k_urls)} new")
        for url in new_k_urls:
            print(f"\n🆕 {url}")
            try:
                data = get_transcript_text_from_url(url)
                title = data.get("title", "")
                category = detect_category(title, url)
                if category == "other":
                    print(f"   ⏭️  Skipped (not Lavrov/Zakharova/Putin): {title[:60]}")
                    seen_urls.add(url)
                    state["seen_urls"] = sorted(seen_urls)
                    _save_state(args.state_path, state)
                    continue
                print(f"   [{category}] 📄 {len(data['text']):,} chars  🤖 Analyzing…")
                result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
                dest = save_digest(content=result, data=data, slug="kremlin", args=args)
                print(f"   ✅ {dest}")
                seen_urls.add(url)
                state["seen_urls"] = sorted(seen_urls)
                _save_state(args.state_path, state)
                processed += 1
            except (SystemExit, Exception) as e:
                print(f"   ⚠️  Skipped {url}: {e}")
                note_pending(e, locals().get("data"), url=url, category=locals().get("category", ""), slug="kremlin")
                failed += 1

    state["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state["last_run_processed"] = processed
    _save_state(args.state_path, state)

    already = (len(seen_yt) - processed) + len(seen_urls)
    print(f"\n🏁 Done — {processed} processed, {failed} skipped, {already} already seen")
    try:
        waiting = write_pending(_PENDING, load_digest_index(Path("digests")))
        print(f"📋 {len(waiting)} found and waiting for a digest → {PENDING_MD}")
    except OSError as e:
        print(f"   ⚠️  pending list not written: {e}")


if __name__ == "__main__":
    main()
