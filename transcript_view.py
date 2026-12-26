"""Parse backfill_transcripts into RU|EN transcript views.

Files:
  {video_id}.txt     — Russian (or primary) caption / stenogram
  {video_id}.en.txt  — optional English companion (official or caption)

Used only by /t/<id> — does not alter digest parsing.
"""
from __future__ import annotations

import re
import json
import hashlib
from pathlib import Path

BACKFILL_DIR = Path(__file__).parent / "backfill_transcripts"
TRANSLATIONS_DIR = Path(__file__).parent / "output/transcript_translations"


def translation_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


DIGESTS_DIR = Path(__file__).parent / "digests"

_YT_IN_URL = re.compile(
    r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
_YT_IN_STEM = re.compile(r"(?:kremlin_|yt_|mfa_)([A-Za-z0-9_-]{11})$")
_MID_ARTICLE = re.compile(
    r"mid\.ru/(?:ru|en)/(?:press_service/"
    r"(?:minister_speeches|spokesman/(?:briefings|answers))"
    r"|foreign_policy/(?:news|international_safety))"
    r"(?:/[^/\s]+)*/(\d+)"
)
# Speaker label: "В.Путин: …", "Tucker Carlson: …", "Sergey Lavrov: …",
# "Вопрос (перевод с английского): …"
_SPEAKER_LINE = re.compile(
    r"^(?:(?:President of Russia|President of the Russian Federation|"
    r"General Director of Channel One)\s+)?("
    r"(?:[A-ZА-ЯЁ]\.)?[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё.\-']{0,48}"
    r"(?:\s+[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё.\-']{0,24}){0,3}"
    r"(?:\s*\([^)]{0,80}\))?"
    r")\s*:\s+(.+)$"
)
_VTT_TS = re.compile(
    r"^\d{2}:\d{2}:\d{2}\.\d+\s*-->\s*\d{2}:\d{2}:\d{2}\.\d+.*$"
)
_NOISE = re.compile(
    r"^(?:WEBVTT|Kind:|Language:|Продолжение следует\.?|\[.*?\]|\(.*?\))$",
    re.I,
)
_PAGE_FOOTER = re.compile(
    r"(?:Publication status|Статус материала|Direct link:|Ссылка на материал:|"
    r"Text version|Текстовая версия|Published in sections:|Опубликован в разделах:).*$",
    re.I | re.S,
)
_MIN_DIALOGUE_TURNS = 5
_PROSE_CHUNK = 520
# Same speaker role is not a translation. Below this length correlation, unequal
# role sequences are exposed as unresolved instead of shown as bilingual pairs.
_UNVERIFIED_ROLE_MIN_PAIRS = 6
_UNVERIFIED_ROLE_CORRELATION = 0.50
_EXTREME_NATIVE_SHORT = 40
_EXTREME_NATIVE_LONG = 400


def youtube_id_for_digest(source: str = "", rel: str = "") -> str | None:
    """Resolve a YouTube video id from frontmatter source or digest filename."""
    m = _YT_IN_URL.search(source or "")
    if m:
        return m.group(1)
    stem = Path(rel or "").stem
    m = _YT_IN_STEM.search(stem)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", stem or ""):
        return stem
    return None


def mid_article_id_for_digest(source: str = "", rel: str = "") -> str | None:
    """Resolve a mid.ru article id from source URL (or mid_ stem)."""
    m = _MID_ARTICLE.search(source or "")
    if m:
        return m.group(1)
    stem = Path(rel or "").stem
    m = re.search(r"_(\d{6,})$", stem or "")
    if m:
        return m.group(1)
    return None


def backfill_path_for(source: str = "", rel: str = "") -> Path | None:
    vid = youtube_id_for_digest(source, rel)
    if vid:
        for name in (f"{vid}.official.ru.txt", f"{vid}.txt"):
            p = BACKFILL_DIR / name
            if p.is_file():
                return p
    mid = mid_article_id_for_digest(source, rel)
    if mid:
        for name in (f"mid_{mid}.official.ru.txt", f"mid_{mid}.txt"):
            p = BACKFILL_DIR / name
            if p.is_file():
                return p
    return None


WHISPER_DIR = Path(__file__).parent / ".cache_whisper"
GIGAAM_DIR = WHISPER_DIR / "gigaam"
GIGAAM_CHECK_DIR = WHISPER_DIR / "gigaam_check"  # for auditing quotes only, never a source

# Screen version recorded in each Whisper .json, so later readers know which checks ran.
# 2: filler and repetition checks restored; videos without usable captions are
# screened on their own signals instead of failing for lack of captions.
WHISPER_CHECK_VERSION = 2

# Lines Whisper invents over silence, music or applause (training-data credits, channel outros).
_WHISPER_FILLER = re.compile(
    r"субтитр\w*\s+(?:сделал|создавал|подготовил|делал)|редактор\s+субтитров|корректор\s+[а-я]\.|"
    r"продолжение\s+следует|спасибо\s+за\s+просмотр|подписывайтесь\s+на\s+(?:наш\s+)?канал|"
    r"ставьте\s+лайки|dimatorzok|amara\.org",
    re.I,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+|\n+")
WHISPER_MAX_REPEAT_RUN = 3  # the same sentence 4+ times in a row is a decoder loop


def mark_whisper_filler(text: str) -> tuple[str, list[str], list[str]]:
    """Return (text, filler lines found, looped sentences found) for a Whisper transcript.

    Text is returned unchanged; callers decide what to do with the findings.
    """
    filler = sorted({m.group(0).lower() for m in _WHISPER_FILLER.finditer(text or "")})
    repetitions: list[str] = []
    run, prev = 0, None
    for sent in _SENTENCE_SPLIT.split(text or ""):
        key = re.sub(r"[^а-яёa-z0-9 ]", "", sent.lower()).strip()
        if len(key.split()) < 3:  # «Спасибо. Спасибо.» over applause is real speech
            continue
        run = run + 1 if key == prev else 1
        prev = key
        if run == WHISPER_MAX_REPEAT_RUN + 1:
            repetitions.append(sent.strip()[:80])
    return text, filler, repetitions


def whisper_repeated_share(text: str, n: int = 8) -> float:
    """Share of n-word windows that occur more than once: the decoder-loop signal.

    Measured: looping Whisper output 0.38-0.71; good output 0.00-0.09;
    clean captions of 4-hour broadcasts 0.000.
    """
    from collections import Counter
    words = re.findall(r"[а-яё0-9]+", (text or "").lower().replace("ё", "е"))
    grams = Counter(" ".join(words[i:i + n]) for i in range(len(words) - n + 1))
    total = sum(grams.values())
    return sum(c for c in grams.values() if c > 1) / total if total else 0.0


def source_candidates(source: str = "", rel: str = "") -> list[tuple[str, Path]]:
    """Every cached Russian source text for a digest as (tier, path), best first.

    Tiers describe the evidence, not the digest's generator:
      gigaam_asr             — local GigaAM transcription; made only where the spoken
                               wording is wanted, so it outranks the edited stenogram
      official_text          — official stenogram cached as *.official.ru.txt
                               (live vs Wayback fetch route is not recorded)
      auto_captions          — YouTube auto-caption text (a .ru.vtt sibling exists)
      uploaded_captions      — captions uploaded by the channel (unverified, like auto)
      whisper_asr            — local Whisper transcription
      cached_text_unlabelled — cached text whose origin is not recorded
    """
    out: list[tuple[str, Path]] = []
    vid = youtube_id_for_digest(source, rel)
    mid = mid_article_id_for_digest(source, rel)
    if vid:
        out.append(("gigaam_asr", GIGAAM_DIR / f"{vid}.txt"))
        out.append(("official_text", BACKFILL_DIR / f"{vid}.official.ru.txt"))
    if mid:
        out.append(("official_text", BACKFILL_DIR / f"mid_{mid}.official.ru.txt"))
    if vid:
        captions = (BACKFILL_DIR / f"{vid}.ru.vtt").is_file()
        tier = "auto_captions" if captions else "cached_text_unlabelled"
        label = BACKFILL_DIR / f"{vid}.source.json"  # written by fetch_yt_transcripts.py
        if label.is_file():
            tier = json.loads(label.read_text(encoding="utf-8")).get("source_tier") or tier
        out.append((tier, BACKFILL_DIR / f"{vid}.txt"))
        out.append(("whisper_asr", WHISPER_DIR / f"{vid}.txt"))
    if mid:
        out.append(("cached_text_unlabelled", BACKFILL_DIR / f"mid_{mid}.txt"))
    return [(tier, p) for tier, p in out if p.is_file()]


def backfill_en_path_for(source: str = "", rel: str = "") -> Path | None:
    vid = youtube_id_for_digest(source, rel)
    if vid:
        p = BACKFILL_DIR / f"{vid}.en.txt"
        if p.is_file():
            return p
    mid = mid_article_id_for_digest(source, rel)
    if mid:
        p = BACKFILL_DIR / f"mid_{mid}.en.txt"
        if p.is_file():
            return p
    return None


def is_roundup_digest(rel: str = "") -> bool:
    """Section-index digests (not full stenograms) — still get a /t index view."""
    return "roundup" in (rel or "").lower()


def roundup_backfill_path(rel: str = "") -> Path:
    stem = Path(rel or "roundup").stem
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem)[:80]
    return BACKFILL_DIR / f"roundup_{safe}.txt"


def materialize_roundup_transcript(rel: str) -> Path | None:
    """Build a prose index transcript from a roundup digest for /t.

    Roundups are editorial section indexes (clip summaries + links), not MFA
    stenograms. The /t page shows that index so coverage is complete and honest.
    """
    if not rel or not is_roundup_digest(rel):
        return None
    dest = roundup_backfill_path(rel)
    if dest.is_file() and dest.stat().st_size > 80:
        return dest
    src = DIGESTS_DIR / rel
    if not src.is_file():
        return None
    raw = src.read_text(encoding="utf-8", errors="replace")
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        body = raw[end + 4 :] if end != -1 else raw
    else:
        body = raw
    lines: list[str] = ["ROUNDUP INDEX (not a full stenogram)", ""]
    for ln in body.replace("\r\n", "\n").split("\n"):
        s = ln.strip()
        if not s:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if s.startswith("#"):
            s = s.lstrip("#").strip()
        if s.startswith("[→") or s.startswith("→"):
            continue
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"[*_]{1,2}", "", s)
        if s:
            lines.append(s)
    text = "\n".join(lines).strip() + "\n"
    if len(text) < 80:
        return None
    BACKFILL_DIR.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    return dest


def has_backfill_transcript(source: str = "", rel: str = "") -> bool:
    if backfill_path_for(source, rel) is not None:
        return True
    if is_roundup_digest(rel):
        return materialize_roundup_transcript(rel) is not None
    return False


def _clean_lines(raw: str) -> list[str]:
    # Cached HTML sometimes puts two speaker turns on one line.
    speakers = {
        m.group(1) for line in raw.splitlines()
        if (m := _SPEAKER_LINE.match(line.strip()))
    }
    if speakers:
        names = "|".join(re.escape(s) for s in sorted(speakers, key=len, reverse=True))
        split_lines = []
        for line in raw.splitlines():
            line = line.strip()
            initial = _SPEAKER_LINE.match(line)
            # A shorter repeated name may be inside the opening speaker title.
            start = initial.start(2) if initial else 0
            split_lines.append(line[:start] + re.sub(
                r"(?<!^)(?<!\S)(" + names + r")\s*:\s+", r"\n\1: ", line[start:], flags=re.I
            ))
        raw = "\n".join(split_lines)
    lines: list[str] = []
    for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = ln.strip()
        if not s or _NOISE.match(s) or _VTT_TS.match(s):
            continue
        if re.fullmatch(r"\d+", s):
            continue
        lines.append(re.sub(r"\s+", " ", s))
    return lines


def _looks_like_dialogue(lines: list[str]) -> bool:
    hits = sum(1 for ln in lines if _SPEAKER_LINE.match(ln))
    if hits < _MIN_DIALOGUE_TURNS:
        return False
    return hits >= max(_MIN_DIALOGUE_TURNS, len(lines) // 8)


def _parse_dialogue(lines: list[str]) -> list[dict]:
    turns: list[dict] = []
    for ln in lines:
        m = _SPEAKER_LINE.match(ln)
        if m:
            turns.append({"speaker": m.group(1).strip(), "text": m.group(2).strip()})
            continue
        if turns:
            turns[-1]["text"] = (turns[-1]["text"] + " " + ln).strip()
        else:
            turns.append({"speaker": "", "text": ln})
    return [t for t in turns if t["text"]]


def _parse_prose(lines: list[str]) -> list[str]:
    blob = " ".join(lines)
    blob = re.sub(r"\s+", " ", blob).strip()
    if not blob:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+(?=[A-ZА-ЯЁ«\"])", blob) if p.strip()]
    if len(parts) <= 1:
        return [blob] if len(blob) <= _PROSE_CHUNK * 2 else _chunk_text(blob)
    paras: list[str] = []
    buf = ""
    for sent in parts:
        if not buf:
            buf = sent
        elif len(buf) + 1 + len(sent) <= _PROSE_CHUNK:
            buf = buf + " " + sent
        else:
            paras.append(buf)
            buf = sent
    if buf:
        paras.append(buf)
    return paras


def _chunk_text(text: str) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        end = min(i + _PROSE_CHUNK, n)
        if end < n:
            cut = text.rfind(" ", i + _PROSE_CHUNK // 2, end)
            if cut > i:
                end = cut
        chunk = text[i:end].strip()
        if chunk:
            out.append(chunk)
        i = end if end > i else n
    return out


def parse_transcript_text(raw: str) -> dict:
    """Return {mode: 'dialogue'|'prose', turns: [...], paragraphs: [...]}."""
    raw = _PAGE_FOOTER.sub("", raw)
    lines = _clean_lines(raw)
    if _looks_like_dialogue(lines):
        turns = _parse_dialogue(lines)
        if len(turns) >= _MIN_DIALOGUE_TURNS:
            for t in turns:
                t["text"] = _PAGE_FOOTER.sub("", t["text"]).strip()
            turns = [t for t in turns if t["text"]]
            return {"mode": "dialogue", "turns": turns, "paragraphs": []}
    return {"mode": "prose", "turns": [], "paragraphs": _parse_prose(lines)}


def _speaker_role(speaker: str) -> str:
    s = (speaker or "").lower()
    if s.startswith("вопрос") or s.startswith("question"):
        return "question"
    if s.startswith("ответ") or s.startswith("answer"):
        return "answer"
    if "пут" in s or "putin" in s:
        return "putin"
    if "лавров" in s or "lavrov" in s:
        return "lavrov"
    if "захар" in s or "zakharova" in s:
        return "zakharova"
    if "карл" in s or "carlson" in s or "tucker" in s:
        return "carlson"
    if "медвед" in s or "medvedev" in s:
        return "medvedev"
    if "оуэн" in s or "owen" in s:
        return "owen"
    return re.sub(r"\s+", " ", s).strip() or "other"


def _speaker_roles(turns: list[dict]) -> list[str]:
    return [_speaker_role(t["speaker"]) if t["speaker"].strip() else "" for t in turns]


def _equal_speaker_role_sequence(ru_turns: list[dict], en_turns: list[dict]) -> bool:
    ru_r, en_r = _speaker_roles(ru_turns), _speaker_roles(en_turns)
    return bool(ru_r) and all(ru_r) and ru_r == en_r and len(ru_turns) == len(en_turns)


def _length_correlation(xs: list[int], ys: list[int]) -> float | None:
    n = len(xs)
    if n < _UNVERIFIED_ROLE_MIN_PAIRS or n != len(ys):
        return None
    mean_x, mean_y = sum(xs) / n, sum(ys) / n
    num = sum((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys))
    dev_x = sum((a - mean_x) ** 2 for a in xs) ** 0.5
    dev_y = sum((b - mean_y) ** 2 for b in ys) ** 0.5
    if dev_x == 0 or dev_y == 0:
        return None
    return num / (dev_x * dev_y)


def native_role_alignment_unverified(rows: list[dict]) -> bool:
    """True when greedy same-role pairs do not track each other in length.

    Equal speaker sequences are left to the caller. This does not certify the
    pairs it keeps: similar length is only a screen against wholesale shifts.
    """
    paired = [row for row in rows if row.get("ru") and row.get("en") and row["en"].get("kind") != "unaligned"]
    score = _length_correlation(
        [len(row["ru"]["text"]) for row in paired],
        [len(row["en"]["text"]) for row in paired],
    )
    return score is not None and score < _UNVERIFIED_ROLE_CORRELATION


def _extreme_native_mismatch(ru_text: str, en_text: str) -> bool:
    short, long = sorted((len(ru_text), len(en_text)))
    return short <= _EXTREME_NATIVE_SHORT and long >= _EXTREME_NATIVE_LONG


def align_bilingual_rows(ru_turns: list[dict], en_turns: list[dict]) -> list[dict]:
    """Build RU|EN table rows.

    When both sides have the same speaker-role sequence, zip by index.
    Otherwise fall back to greedy role matching with pads. Matching roles are
    not semantic correspondence; load_transcript detaches pairs that fail the
    length screen.
    """
    if not ru_turns and not en_turns:
        return []

    ru_r, en_r = _speaker_roles(ru_turns), _speaker_roles(en_turns)
    if _equal_speaker_role_sequence(ru_turns, en_turns):
        return [{"ru": ru_turns[i], "en": en_turns[i]} for i in range(len(ru_turns))]

    rows: list[dict] = []
    i = j = 0
    while i < len(ru_turns) or j < len(en_turns):
        if i < len(ru_turns) and j < len(en_turns):
            ri, rj = ru_r[i], en_r[j]
            if ri and ri == rj:
                rows.append({"ru": ru_turns[i], "en": en_turns[j]})
                i += 1
                j += 1
                continue
            if ri and j + 1 < len(en_turns) and ri == en_r[j + 1]:
                rows.append({"ru": None, "en": en_turns[j]})
                j += 1
                continue
            if rj and i + 1 < len(ru_turns) and rj == ru_r[i + 1]:
                rows.append({"ru": ru_turns[i], "en": None})
                i += 1
                continue
            # Different speakers are not evidence of a translation pair.
            rows.append({"ru": ru_turns[i], "en": None})
            rows.append({"ru": None, "en": {**en_turns[j], "kind": "unaligned"}})
            i += 1
            j += 1
            continue
        if i < len(ru_turns):
            rows.append({"ru": ru_turns[i], "en": None})
            i += 1
        else:
            rows.append({"ru": None, "en": en_turns[j]})
            j += 1
    return rows


def load_transcript(source: str = "", rel: str = "") -> dict | None:
    """Load RU (+ optional EN) backfill and build bilingual table rows."""
    path = backfill_path_for(source, rel)
    if not path and is_roundup_digest(rel):
        path = materialize_roundup_transcript(rel)
    if not path:
        return None
    ru = parse_transcript_text(path.read_text(encoding="utf-8", errors="replace"))
    en_path = backfill_en_path_for(source, rel)
    en = None
    if en_path:
        en = parse_transcript_text(en_path.read_text(encoding="utf-8", errors="replace"))

    has_en = bool(en and (en["turns"] or en["paragraphs"]))
    mode = ru["mode"]
    unverified_role_pairs = False
    if has_en and en["mode"] == "dialogue" and ru["mode"] == "dialogue":
        mode = "dialogue"
        rows = align_bilingual_rows(ru["turns"], en["turns"])
        unverified_role_pairs = (
            not _equal_speaker_role_sequence(ru["turns"], en["turns"])
            and native_role_alignment_unverified(rows)
        )
    elif has_en and (ru["mode"] == "prose" or en["mode"] == "prose"):
        mode = "prose"
        ru_paras = ru["paragraphs"] or [t["text"] for t in ru["turns"]]
        en_paras = en["paragraphs"] or [t["text"] for t in en["turns"]]
        # Independent language chunk boundaries are not evidence of alignment.
        rows = [{"ru": {"speaker": "", "text": text}, "en": None} for text in ru_paras]
        rows.extend({"ru": None, "en": {"speaker": "", "text": text, "kind": "unaligned"}} for text in en_paras)
    else:
        # RU only — still emit two-column rows (EN empty)
        if ru["mode"] == "dialogue":
            rows = [{"ru": t, "en": None} for t in ru["turns"]]
        else:
            rows = [{"ru": {"speaker": "", "text": p}, "en": None} for p in ru["paragraphs"]]

    try:
        translations = json.loads((TRANSLATIONS_DIR / (path.name + ".json")).read_text())
        if not isinstance(translations, dict):
            translations = {}
    except (OSError, ValueError):
        translations = {}
    displaced = []
    for row in rows:
        companion = row.get("en")
        original = row.get("ru")
        if not original or not companion or companion.get("kind") == "unaligned":
            continue
        # Keep Russian indexes fixed: move the companion to the end instead of re-pairing.
        if unverified_role_pairs or _extreme_native_mismatch(original["text"], companion["text"]):
            displaced.append({"ru": None, "en": {**companion, "kind": "unaligned"}})
            row["en"] = None
    for row in rows:
        if row.get("ru"):
            text = translations.get(translation_key(row["ru"]["text"]))
            if isinstance(text, str) and text.strip():
                # Exact-source translations take precedence over speaker-only pairing.
                if row.get("en") and row["en"]["text"] != text:
                    displaced.append({"ru": None, "en": {**row["en"], "kind": "unaligned"}})
                row["en"] = {"speaker": row["ru"]["speaker"], "text": text, "kind": "generated"}
    rows.extend(displaced)  # Preserve companion text and existing Russian row anchors.

    return {
        "mode": mode,
        "has_en": has_en,
        "rows": rows,
        "turns": ru["turns"],  # backward-compat for older tests
        "paragraphs": ru["paragraphs"],
        "path": path.name,
        "video_id": path.stem,
        "en_path": en_path.name if en_path else None,
        "themes_nav": [],
        "en_mode": "unaligned_companion" if any((r.get("en") or {}).get("kind") == "unaligned" for r in rows) else ("stenogram" if has_en else "none"),
    }


def _norm_ru_match(s: str) -> str:
    """Normalize Russian for quote→row matching (soft, punctuation-tolerant)."""
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[…]+", " ", s)
    s = re.sub(r"[«»\"“”„]", "", s)
    s = re.sub(r"[^\w\sа-яА-Я]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def map_digest_evidence(parsed: dict | None, themes: list | None) -> None:
    """Map complete digest quotes to original Russian, never guessed theme positions."""
    pieces, spans = [], []
    cursor, previous = 0, None
    for i, row in enumerate((parsed or {}).get("rows", [])):
        ru = row.get("ru")
        if i:
            different_speakers = (ru and previous and ru.get("speaker")
                                  and previous.get("speaker")
                                  and ru["speaker"] != previous["speaker"])
            separator = "\0" if not ru or not previous or different_speakers else " "
            pieces.append(separator)
            cursor += len(separator)
        text = _norm_ru_match((ru or {}).get("text", ""))
        spans.append((i, cursor, cursor + len(text)))
        pieces.append(text)
        cursor += len(text)
        previous = ru
    original = "".join(pieces)
    for theme in themes or []:
        theme["evidence"] = []
        for n, quote in enumerate(theme.get("quotes") or [], 1):
            ru = quote.get("ru", "") if isinstance(quote, dict) else quote
            needle = _norm_ru_match(ru)
            pattern = re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")
            match = pattern.search(original) if len(needle) >= 12 else None
            index = next((i for i, start, end in spans
                          if match and start <= match.start() < end), None)
            end_row = next((i for i, start, end in spans
                            if match and start < match.end() <= end), None)
            theme["evidence"].append({"n": n, "ru": ru,
                                      "anchor": f"tr-row-{index}" if index is not None else None,
                                      "start_row": index, "end_row": end_row})


def _find_row_for_quote(rows: list[dict], quote_ru: str, used: set[int]) -> int | None:
    needle = _norm_ru_match(quote_ru)
    if len(needle) < 12:
        return None
    prefix = needle[: min(48, len(needle))]
    for i, row in enumerate(rows):
        if i in used:
            continue
        ru = row.get("ru")
        if not ru:
            continue
        hay = _norm_ru_match(ru.get("text") or "")
        if not hay:
            continue
        if needle in hay or prefix in hay:
            return i
    # Token overlap fallback for ellipsis-heavy digest quotes
    ntoks = [t for t in needle.split() if len(t) > 3]
    if len(ntoks) < 3:
        return None
    best_i, best_score = None, 0.0
    for i, row in enumerate(rows):
        if i in used:
            continue
        ru = row.get("ru")
        if not ru:
            continue
        hay = _norm_ru_match(ru.get("text") or "")
        if len(hay) < 20:
            continue
        hset = set(hay.split())
        hit = sum(1 for t in ntoks if t in hset)
        score = hit / len(ntoks)
        if score > best_score and score >= 0.55:
            best_score, best_i = score, i
    return best_i


def enrich_transcript_with_themes(parsed: dict, themes: list | None) -> dict:
    """Attach digest theme nav + optional digest-gloss EN when no stenogram EN.

    themes: list from app.parse_themes (n, title_en, summary_en, quotes[{ru,en}]).
    Mutates a shallow copy of rows; returns the same parsed dict enriched.
    """
    if not parsed:
        return parsed
    rows = [dict(r) for r in (parsed.get("rows") or [])]
    for r in rows:
        if r.get("ru"):
            r["ru"] = dict(r["ru"])
        if r.get("en"):
            r["en"] = dict(r["en"])

    has_stenogram = bool(parsed.get("has_en"))
    companion_mode = "unaligned_companion" if any((r.get("en") or {}).get("kind") == "unaligned" for r in rows) else "stenogram"
    if not themes or not rows:
        parsed["rows"] = rows
        parsed["themes_nav"] = []
        parsed["en_mode"] = "house_translation" if any((r.get("en") or {}).get("kind") == "generated" for r in rows) else (companion_mode if has_stenogram else "none")
        return parsed

    used: set[int] = set()
    anchors: list[tuple] = []
    for t in themes:
        n = int(t.get("n") or 0)
        title = (t.get("title_en") or f"Theme {n}").strip()
        summary = (t.get("summary_en") or "").strip()
        quotes = t.get("quotes") or []
        row_idx = None
        for q in quotes:
            qi = _find_row_for_quote(rows, q.get("ru") or "", used)
            if qi is not None:
                row_idx = qi
                break
        if row_idx is None:
            # Place after previous anchor so TOC still progresses through the text
            prev = anchors[-1][2] + max(1, len(rows) // max(len(themes) * 2, 1)) if anchors else 0
            row_idx = min(prev, len(rows) - 1)
            while row_idx in used and row_idx < len(rows) - 1:
                row_idx += 1
        used.add(row_idx)
        anchors.append((n, title, row_idx, summary, quotes))

    anchors.sort(key=lambda a: (a[2], a[0]))
    # Resolve collisions (same row) by nudging later themes forward
    last = -1
    fixed: list[tuple] = []
    for n, title, idx, summary, quotes in anchors:
        if idx <= last:
            idx = min(last + 1, len(rows) - 1)
        last = idx
        fixed.append((n, title, idx, summary, quotes))
    anchors = fixed

    themes_nav = []
    for n, title, idx, summary, quotes in anchors:
        rows[idx]["theme_n"] = n
        rows[idx]["theme_title_en"] = title
        rows[idx]["theme_start"] = True
        themes_nav.append({"n": n, "title_en": title, "anchor": f"tr-theme-{n}"})

    en_mode = companion_mode if has_stenogram else "digest_gloss"
    if en_mode == "digest_gloss":
        for i, (n, title, idx, summary, quotes) in enumerate(anchors):
            end = anchors[i + 1][2] if i + 1 < len(anchors) else len(rows)
            gloss_parts = []
            if summary:
                gloss_parts.append(summary)
            # Prefer putting matching quote translations on the start row too
            start_hay = _norm_ru_match((rows[idx].get("ru") or {}).get("text") or "")
            for q in quotes:
                qru = _norm_ru_match(q.get("ru") or "")
                qen = (q.get("en") or "").strip()
                if qen and qru and len(qru) >= 12 and (qru in start_hay or qru[:40] in start_hay):
                    gloss_parts.append(f"“{qen}”")
            if gloss_parts and not rows[idx].get("en"):
                rows[idx]["en"] = {
                    "speaker": "",
                    "text": "\n\n".join(gloss_parts),
                    "kind": "gloss",
                }
            for j in range(idx + 1, end):
                ru = rows[j].get("ru")
                if not ru or rows[j].get("en"):
                    continue
                hay = _norm_ru_match(ru.get("text") or "")
                for q in quotes:
                    qru = _norm_ru_match(q.get("ru") or "")
                    qen = (q.get("en") or "").strip()
                    if not qen or len(qru) < 12:
                        continue
                    if qru in hay or qru[:40] in hay:
                        rows[j]["en"] = {"speaker": "", "text": qen, "kind": "quote"}
                        break

    parsed["rows"] = rows
    parsed["themes_nav"] = themes_nav
    parsed["en_mode"] = "house_translation" if any((r.get("en") or {}).get("kind") == "generated" for r in rows) else en_mode
    return parsed
