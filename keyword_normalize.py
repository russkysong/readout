"""Canonical keyword map for dashboard filter/cloud and topic wiki.

Read-time merge: spelling/case/acronym aliases → one display form; drop
generic noise tags; never collapse keep_separate pairs (those are policy
for semantic merge only).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).parent
_CFG_PATH = _ROOT / "keyword_aliases.json"

# Theme-title leftovers that should never be filter chips
_JUNK_RE = re.compile(
    r"\b(framing|overarching|rhetorical|as shared|as a |as an )\b"
    r"| as |^and |\blongstanding\b.*\bpartner\b",
    re.I,
)


@lru_cache(maxsize=1)
def _cfg() -> dict:
    if not _CFG_PATH.is_file():
        return {"aliases": {}, "denylist": [], "keep_separate": [], "bad_merge_pairs": []}
    return json.loads(_CFG_PATH.read_text(encoding="utf-8"))


def reload_config() -> None:
    """Clear cached config (tests)."""
    _cfg.cache_clear()


def _norm_key(s: str) -> str:
    s = s.strip().strip("\"'`")
    s = re.sub(r"[-_/]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def alias_map() -> dict[str, str]:
    """lower/normalized form → canonical display string."""
    return dict(_cfg().get("aliases") or {})


def denylist() -> set[str]:
    return {x.lower() for x in (_cfg().get("denylist") or [])}


def bad_merge_pairs() -> list[tuple[str, str]]:
    pairs = []
    for p in _cfg().get("bad_merge_pairs") or []:
        if len(p) >= 2:
            pairs.append((p[0], p[1]))
    return pairs


def is_junk(tag: str) -> bool:
    t = tag.strip()
    if not t or len(t) > 48:
        return True
    if _JUNK_RE.search(t):
        return True
    # multi-word title-case analysis leftovers
    if len(t.split()) >= 5 and t[0].isupper():
        return True
    return False


def canonicalize(tag: str, *, drop_denylist: bool = True) -> str | None:
    """Return canonical display form, or None if dropped (denylist/junk)."""
    if not tag or not str(tag).strip():
        return None
    raw = str(tag).strip().strip("\"'")
    if is_junk(raw):
        return None
    key = _norm_key(raw)
    if not key:
        return None
    if drop_denylist and key in denylist():
        return None
    aliases = alias_map()
    if key in aliases:
        return aliases[key]
    # light case fold for known single-token Title/lower pairs not in map:
    # keep original spacing, collapse internal whitespace
    return re.sub(r"\s+", " ", raw).strip()


def normalize_keywords(tags: list[str], *, drop_denylist: bool = True) -> list[str]:
    """Canonicalize, drop empties/junk/denylist, dedupe (order preserved)."""
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        c = canonicalize(t, drop_denylist=drop_denylist)
        if not c:
            continue
        sk = c.lower()
        if sk in seen:
            continue
        seen.add(sk)
        out.append(c)
    return out


def expand_query(q: str) -> set[str]:
    """Forms that should match the same digests as q (for search/filter)."""
    forms: set[str] = set()
    if not q or not q.strip():
        return forms
    raw = q.strip()
    forms.add(raw.lower())
    c = canonicalize(raw, drop_denylist=False)
    if c:
        forms.add(c.lower())
    # reverse: any alias that maps to the same canonical
    target = (c or raw).lower()
    target_key = _norm_key(c or raw)
    for alias_key, canon in alias_map().items():
        if _norm_key(canon) == target_key or canon.lower() == target:
            forms.add(alias_key)
            forms.add(canon.lower())
    return forms


def keyword_matches(needle: str, keywords: list[str]) -> bool:
    """True if needle matches any keyword via equality, alias, or partial tag.

    Substring only runs needle→tag (user typed a prefix/partial of a chip),
    never tag→needle (that made short tags like "special" match the SVO phrase).
    """
    if not needle or not needle.strip():
        return True
    n_lo = needle.strip().lower()
    forms = {f.lower() for f in expand_query(needle)}
    for k in keywords:
        kl = k.lower()
        if kl in forms or n_lo == kl:
            return True
        # min 4 chars so "svo" does not false-hit "Svoboda"
        if len(n_lo) >= 4 and n_lo in kl:
            return True
        ck = canonicalize(k, drop_denylist=False)
        if ck and ck.lower() in forms:
            return True
    return False


def bad_merge(a: str, b: str) -> bool:
    """True if a and b must not be merged into one topic wiki page."""
    if not a or not b:
        return False
    al, bl = a.lower(), b.lower()
    if al == bl:
        return False
    # de-…ization morphology trap
    deiz = re.compile(r"^de.+(iz|is)ation$", re.I)
    if deiz.match(a) and deiz.match(b):
        return True
    for x, y in bad_merge_pairs():
        xl, yl = x.lower(), y.lower()
        if (al == xl and bl == yl) or (al == yl and bl == xl):
            return True
        # also if either side is an alias of the pair members
        ca = (canonicalize(a, drop_denylist=False) or a).lower()
        cb = (canonicalize(b, drop_denylist=False) or b).lower()
        if (ca == xl and cb == yl) or (ca == yl and cb == xl):
            return True
    return False


def aliases_for_js() -> dict[str, str]:
    """Map every normalized alias key → canonical (for client filter)."""
    return alias_map()
