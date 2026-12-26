"""View model for topic pages (/topics/<slug>/). No Flask; testable on its own.

A topic is defined in topics/<slug>.yaml. A digest theme joins the topic when its
EN or RU title matches the topic's patterns. The page regroups the RU/EN quote
pairs those themes already carry, so no text is translated or written here.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable

import yaml

ROOT = Path(__file__).parent
TOPICS_DIR = ROOT / "topics"
OTHER_THREAD = {"key": "other", "en": "Other", "ru": "Прочее"}
QUOTES_SHOWN = 2          # quote pairs per theme on the page (a topic may set quotes_shown); the rest are in the digest
SUMMARY_CHARS = 260

SPEAKERS = (
    ("putin", "Putin"), ("lavrov", "Lavrov"), ("zakharova", "Zakharova"),
    ("mishustin", "Mishustin"), ("nabiullina", "Nabiullina"), ("medvedev", "Medvedev"),
)
FORMAT_LABELS = {"briefing": "Briefing", "interview": "Interview", "qa": "Q&A", "meeting": "Meeting"}


def load_defs(directory: Path = TOPICS_DIR) -> dict[str, dict]:
    """slug → topic definition, in file-name order."""
    defs: dict[str, dict] = {}
    for f in sorted(directory.glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        slug = d.get("slug") or f.stem
        d["slug"] = slug
        defs[slug] = d
    return defs


def _compile(defn: dict) -> tuple[list[re.Pattern], list[dict]]:
    m = defn.get("match") or {}
    pats = [re.compile(p, re.I) for p in m.get("title") or []]
    pats += [re.compile(p) for p in m.get("title_exact") or []]
    threads = [
        {**t, "_re": [re.compile(p, re.I) for p in t.get("terms") or []]}
        for t in defn.get("threads") or []
    ]
    return pats, threads


def _not_pats(defn: dict) -> list[re.Pattern]:
    """Case-insensitive title patterns that keep a theme out (e.g. "bad faith")."""
    return [re.compile(p, re.I) for p in (defn.get("match") or {}).get("not_title") or []]


def theme_matches(theme: dict, pats: list[re.Pattern], nots: Iterable[re.Pattern] = ()) -> bool:
    title = f"{theme.get('title_en', '')} {theme.get('title_ru', '')}"
    return any(p.search(title) for p in pats) and not any(n.search(title) for n in nots)


def pick_thread(theme: dict, threads: list[dict]) -> dict:
    """Thread with the most term hits: a hit in the title counts 3, in the summary 1.
    Ties go to the thread listed first; no hits at all → Other."""
    title = f"{theme.get('title_en', '')} {theme.get('title_ru', '')}"
    summary = f"{theme.get('summary_en') or ''} {theme.get('summary_ru') or ''}"
    best, best_score = OTHER_THREAD, 0
    for t in threads:
        score = sum(3 * bool(p.search(title)) + bool(p.search(summary)) for p in t["_re"])
        if score > best_score:
            best, best_score = t, score
    return best


_NAME_RU = {"putin": "Путин", "lavrov": "Лавров", "zakharova": "Захаров",
            "mishustin": "Мишустин", "nabiullina": "Набиуллин", "medvedev": "Медведев"}


def speaker_of(item: dict, speaker_line: str = "") -> tuple[str, str]:
    """Main speaker from the digest's category, else from its speaker line."""
    for cat in item.get("categories") or [item.get("category", "")]:
        for key, label in SPEAKERS:
            if cat.startswith(key):
                return key, label
    line = speaker_line.lower()
    for key, label in SPEAKERS:
        if key in line or _NAME_RU[key].lower() in line:
            return key, label
    return "other", "Other"


_SEVERAL = re.compile(r"\b(?:others?|leaders|officials|participants|heads of|representatives)\b", re.I)
# People who only ask questions; their lines are not quoted.
_ASKER = re.compile(r"interviewer|journalist|moderator|\bhost\b|correspondent|questioner|reporter|anchor|"
                    r"ведущ|корреспондент|журналист|интервьюер", re.I)
# "Vladimir Putin, President of Russia": a job title after a comma, not a second person.
_TITLE_ONLY = re.compile(r"^(?:the\s+)?(?:president|prime|minister|foreign|deputy|secretary|director|chair|"
                         r"head|spokes|ambassador|official|press|президент|министр|глава|председател|официальн)", re.I)


def several_speakers(speaker_line: str) -> bool:
    """True when the digest's speaker line names more than one person who answers."""
    people = []
    for chunk in (speaker_line or "").split(";"):
        for i, part in enumerate(re.split(r",|\band\b|\bи\b", chunk)):
            part = part.strip()
            if not part or _ASKER.search(part) or (i and _TITLE_ONLY.match(part)):
                continue
            people.append(part)
    return len(people) > 1 or bool(_SEVERAL.search(speaker_line or ""))


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _clip(text: str, n: int = SUMMARY_CHARS) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0].rstrip(",;:—-")
    return cut + "…"


def build_topic(
    defn: dict,
    items: Iterable[dict],
    digest_for: Callable[[dict], tuple[list[dict] | None, str]],
) -> dict:
    """Collect matching themes from `items` (newest first) into the page view.

    `digest_for(item)` returns (that digest's parsed themes or None, its speaker line).
    """
    pats, threads = _compile(defn)
    nots = _not_pats(defn)
    shown = int(defn.get("quotes_shown") or QUOTES_SHOWN)
    excluded = {(e.get("digest"), int(e.get("theme", 0))) for e in defn.get("exclude") or []}
    seen_quotes: set[str] = set()
    entries: list[dict] = []
    for it in items:
        themes, speaker_line = digest_for(it)
        for t in themes or []:
            if not theme_matches(t, pats, nots) or (it["id"], t["n"]) in excluded:
                continue
            quotes = []
            for q in t.get("quotes") or []:
                key = _norm(q.get("ru", ""))[:160]
                if not key or key in seen_quotes:
                    continue
                seen_quotes.add(key)
                quotes.append(q)
            # The same event as article and video: drop the second copy's theme
            # when every quote it had is already on the page.
            if t.get("quotes") and not quotes:
                continue
            thread = pick_thread(t, threads)
            spk_key, spk_label = speaker_of(it, speaker_line)
            entries.append({
                "id": it["id"],
                "date": it.get("date", ""),
                "year": (it.get("date") or "")[:4],
                "speaker_key": spk_key,
                "speaker": spk_label,
                # Several people speak and the quote names none: say so rather than
                # credit every line to the main speaker.
                "with_others": several_speakers(speaker_line),
                "speaker_line": speaker_line,
                "format": FORMAT_LABELS.get(it.get("format", ""), ""),
                "digest_title": it.get("display_title") or it.get("title", ""),
                "official": it.get("official", ""),
                "n": t["n"],
                "title_en": t.get("title_en", ""),
                "title_ru": t.get("title_ru", ""),
                "summary_en": _clip(t.get("summary_en", "")),
                "thread": thread["key"],
                "quotes": quotes[:shown],
                "quotes_all": quotes,
                "more": max(0, len(quotes) - shown),
            })

    thread_counts = Counter(e["thread"] for e in entries)
    thread_list = [
        {"key": t["key"], "en": t["en"], "ru": t.get("ru", ""), "count": thread_counts[t["key"]]}
        for t in [*threads, OTHER_THREAD] if thread_counts[t["key"]]
    ]
    spk_counts = Counter(e["speaker_key"] for e in entries)
    labels = dict(SPEAKERS) | {"other": "Other"}
    speaker_list = [{"key": k, "label": labels[k], "count": c} for k, c in spk_counts.most_common()]

    years = sorted({e["year"] for e in entries if e["year"]})
    year_counts = Counter(e["year"] for e in entries)
    coverage = [
        {"year": str(y), "n": year_counts[str(y)]}
        for y in range(int(years[0]), int(years[-1]) + 1)
    ] if years else []

    return {
        "slug": defn["slug"],
        "kind": defn.get("kind", "theme"),
        "title_en": defn.get("title_en", defn["slug"]),
        "title_ru": defn.get("title_ru", ""),
        "scope_en": (defn.get("scope_en") or "").strip(),
        "entries": entries,
        "threads": thread_list,
        "speakers": speaker_list,
        "coverage": coverage,
        "coverage_max": max((c["n"] for c in coverage), default=0),
        "pins": _pins(defn, entries),
        "n_themes": len(entries),
        "n_digests": len({e["id"] for e in entries}),
        "n_quotes": sum(len(e["quotes"]) + e["more"] for e in entries),
        "first_year": years[0] if years else "",
        "last_year": years[-1] if years else "",
    }


def _pins(defn: dict, entries: list[dict]) -> list[dict]:
    """Pinned key lines, matched by digest id and the start of the RU quote."""
    out = []
    for pin in defn.get("pins") or []:
        start = _norm(pin.get("ru", ""))
        for e in entries:
            if e["id"] != pin.get("digest"):
                continue
            q = next((q for q in e["quotes_all"] if _norm(q.get("ru", "")).startswith(start)), None)
            if q:
                out.append({"quote": q, "entry": e})
                break
    return out


def _covers(scope: str) -> str:
    """'What Russian officials say about X: a, b and c. Themes are…' → 'A, b and c.'"""
    text = scope.split(". ")[0].split(": ", 1)[-1].rstrip(".")
    return f"{text[:1].upper()}{text[1:]}."


def hub(defs: dict[str, dict], views: dict[str, dict]) -> list[dict]:
    """Rows for /topics/: one per topic that has at least one theme."""
    return [
        {"slug": s, "kind": v["kind"], "title_en": v["title_en"], "title_ru": v["title_ru"], "covers": _covers(v["scope_en"]),
         "n_themes": v["n_themes"], "n_digests": v["n_digests"],
         "first_year": v["first_year"], "last_year": v["last_year"]}
        for s, v in views.items() if s in defs and v["n_themes"]
    ]
