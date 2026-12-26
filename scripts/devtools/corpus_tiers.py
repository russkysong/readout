"""Corpus triage helpers — skip short protocol / micro clips for ASR & translate.

Reads output/corpus-tiers.csv when present; falls back to duration×title heuristics.
"""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # repo root
TIERS_CSV = ROOT / "output" / "corpus-tiers.csv"

SKIP_PRIORITIES = frozenset({"skip_asr"})
HOLD_PRIORITIES = frozenset({"hold"})

HEAVY = re.compile(
    r"(интервью|пресс-конференц|прямой лини|коллеги|брифинг|послание|валда|"
    r"форум|итог(?:и|ов)|заявлен|ответы?\s+.+\s+на вопросы|interview|briefing|"
    r"press conference)",
    re.I,
)
PROTOCOL = re.compile(
    r"(^встреч[аи]\s+с\b|^бесед[аы]\s+с\b|телефонн|вручен|наград|поздравлен|"
    r"возложен|прибыт|убыт|осмотр|начала переговоров|на полях|"
    r"с Президентом|с Премьер|с Министром|Лавров и [А-ЯA-Z]|С\.Лавров и )",
    re.I,
)


@lru_cache(maxsize=1)
def _tiers_by_video() -> dict[str, dict]:
    if not TIERS_CSV.exists():
        return {}
    out = {}
    with TIERS_CSV.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            vid = (row.get("video_id") or "").strip()
            if vid:
                out[vid] = row
    return out


def classify(duration_s: float | None, title: str, category: str = "") -> tuple[str, str]:
    """Return (tier, asr_priority)."""
    t = title or ""
    if duration_s == 0:
        return "fix_meta", "hold"
    if duration_s is None:
        return "unknown_duration", "hold"
    heavy = bool(HEAVY.search(t)) or category in {
        "lavrov_interview",
        "putin_interview",
        "putin_press_conference",
        "putin_direct_line",
        "putin_valdai",
        "zakharova_briefing",
    }
    protocol = bool(PROTOCOL.search(t))
    if duration_s < 150:
        return ("short_substantive", "light") if heavy else ("micro_protocol", "skip_asr")
    if duration_s < 600:
        if heavy and not protocol:
            return "short_substantive", "light"
        if protocol:
            return "short_meeting", "skip_asr"
        return "short_review", "light"
    if duration_s < 1200 and protocol and not heavy:
        return "short_meeting", "skip_asr"
    return "keep", "queue"


def asr_priority_for_video(video_id: str) -> str | None:
    row = _tiers_by_video().get(video_id)
    return row.get("asr_priority") if row else None


def should_skip_asr(
    video_id: str = "",
    *,
    duration_s: float | None = None,
    title: str = "",
    category: str = "",
) -> bool:
    """True → do not spend Whisper/translate effort (catalog only)."""
    if video_id:
        prio = asr_priority_for_video(video_id)
        if prio in SKIP_PRIORITIES:
            return True
        if prio is not None:
            return False
    _tier, prio = classify(duration_s, title, category)
    return prio in SKIP_PRIORITIES
