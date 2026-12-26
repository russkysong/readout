#!/usr/bin/env python3
"""Build keyword-map.json — occurrence map for Style A timeline drawer.

For each canonical keyword: dated list of theme-level contexts
(speaker, format, counterpart, theme title, co-keywords, digest link).

No embeddings. No glossary. Pure inverted index over digests.

Run:  python3 scripts/devtools/build_keyword_map.py   (from the repo root)
Out:  keyword-map.json  (can be rebuilt at any time)
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # repo root; app.py reads keyword-map.json there
sys.path.insert(0, str(ROOT))

from app import DIGESTS_DIR, _parse_fm, _build_index  # noqa: E402
from keyword_normalize import canonicalize, normalize_keywords  # noqa: E402

OUT = ROOT / "keyword-map.json"
MIN_DIGESTS = 3  # unique digests; drop sparse tags
MAX_PER_KEYWORD = 80  # newest first; UI can page further
# Person/channel tags are not agenda contexts
_SKIP_LABELS = frozenset({
    "lavrov", "putin", "zakharova", "mfa", "russia", "russian",
    "moscow", "sergey lavrov", "vladimir putin", "maria zakharova",
})

# ## Key Theme 1: Title  |  ## Theme 1: Title  |  ## Ключевая тема 1: …
_THEME_HEAD = re.compile(
    r"^##\s+(?:Key\s+)?Theme\s+(\d+)\s*:\s*(.+)$"
    r"|^##\s+Ключев\w*\s+тем\w*\s+(\d+)\s*:\s*(.+)$",
    re.M | re.I,
)
_KW_LINE = re.compile(r"^\*\*Keywords:\*\*\s*(.+)$", re.M | re.I)


def _speaker_from(it: dict) -> str:
    c = (it.get("category") or "").lower()
    for name in ("lavrov", "putin", "zakharova", "mishustin", "nabiullina", "medvedev"):
        if c.startswith(name):
            return name.capitalize()
    return ""


def _split_themes(body: str) -> list[dict]:
    """Return [{n, title, keywords}] from English (or only) theme sections."""
    # Prefer English half when RU section exists
    m_ru = re.search(r"^#\s+.*(?:Русск|Russian|Анализ)", body, re.M | re.I)
    en_body = body[: m_ru.start()] if m_ru else body

    heads = list(_THEME_HEAD.finditer(en_body))
    if not heads:
        heads = list(_THEME_HEAD.finditer(body))
        en_body = body
    if not heads:
        return []

    out = []
    for i, h in enumerate(heads):
        n = int(h.group(1) or h.group(3) or 0)
        title = (h.group(2) or h.group(4) or "").strip()
        title = re.split(r"\s*[—–]\s*", title)[0].strip().rstrip(":")
        start = h.end()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(en_body)
        block = en_body[start:end]
        raw_kws = []
        km = _KW_LINE.search(block)
        if km:
            raw_kws = [s.strip() for s in km.group(1).split(",") if s.strip()]
        kws = normalize_keywords(raw_kws)
        out.append({"n": n, "title": title, "keywords": kws})
    return out


def _canon_list(tags: list[str]) -> list[str]:
    seen, out = set(), []
    for t in tags:
        c = canonicalize(t)
        if not c:
            continue
        key = c.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def main() -> None:
    items = _build_index()
    # keyword (display form) -> list of occurrence dicts
    buckets: dict[str, list[dict]] = defaultdict(list)
    # lower -> display form (first wins = normalized form from canonicalize)
    display: dict[str, str] = {}

    for it in items:
        path = DIGESTS_DIR / it["rel"]
        try:
            text = path.read_text(encoding="utf-8")
            _fm, body = _parse_fm(text)
        except OSError:
            continue

        speaker = _speaker_from(it)
        fmt = it.get("format") or ""
        counterpart = it.get("counterpart") or ""
        base = {
            "date": it.get("date") or "",
            "speaker": speaker,
            "format": fmt,
            "counterpart": counterpart,
            "digest_id": it.get("id") or "",
            "rel": it["rel"],
            "title": it.get("display_title") or it.get("title") or "",
        }

        themes = _split_themes(body)
        doc_kws = _canon_list(it.get("keywords") or [])

        if themes:
            for th in themes:
                theme_kws = _canon_list(th["keywords"]) or doc_kws
                if not theme_kws:
                    continue
                co = theme_kws[:8]
                for kw in theme_kws:
                    key = kw.lower()
                    if key in _SKIP_LABELS:
                        continue
                    display.setdefault(key, kw)
                    row = {
                        "d": base["date"],
                        "sp": base["speaker"],
                        "fmt": base["format"],
                        "id": base["digest_id"],
                        "th": th["title"][:120],
                        "co": [c for c in co if c.lower() != key][:4],
                        "_rel": base["rel"],
                        "_tn": th["n"],
                    }
                    if base["counterpart"]:
                        row["cp"] = base["counterpart"]
                    buckets[key].append(row)
        else:
            # No theme structure (roundup etc.): one row per doc keyword
            for kw in doc_kws:
                key = kw.lower()
                if key in _SKIP_LABELS:
                    continue
                display.setdefault(key, kw)
                row = {
                    "d": base["date"],
                    "sp": base["speaker"],
                    "fmt": base["format"],
                    "id": base["digest_id"],
                    "th": (base["title"] or "")[:100],
                    "co": [c for c in doc_kws if c.lower() != key][:4],
                    "_rel": base["rel"],
                    "_tn": 0,
                }
                if base["counterpart"]:
                    row["cp"] = base["counterpart"]
                buckets[key].append(row)

    keywords_out = {}
    for key, occs in buckets.items():
        # newest first, dedupe same digest+theme_n
        seen = set()
        deduped = []
        for o in sorted(occs, key=lambda x: (x.get("d") or "", x.get("_rel") or ""), reverse=True):
            sig = (o.get("_rel"), o.get("_tn") or 0)
            if sig in seen:
                continue
            seen.add(sig)
            deduped.append(o)
        n_digests = len({o.get("_rel") for o in deduped})
        if n_digests < MIN_DIGESTS:
            continue
        years = Counter(
            (o["d"][:4] for o in deduped if o.get("d") and len(o["d"]) >= 4)
        )
        sp = Counter((o["sp"] for o in deduped if o.get("sp")))
        dates = [o["d"] for o in deduped if o.get("d")]
        label = display.get(key, key)

        def _public_row(o: dict) -> dict:
            row = {
                "d": o.get("d") or "",
                "sp": o.get("sp") or "",
                "fmt": o.get("fmt") or "",
                "id": o.get("id") or "",
                "th": o.get("th") or "",
                "co": o.get("co") or [],
            }
            if o.get("cp"):
                row["cp"] = o["cp"]
            # keep rel only when public id missing (legacy open)
            if not row["id"] and o.get("_rel"):
                row["rel"] = o["_rel"]
            # drop empty co / fmt / sp to shrink JSON
            if not row["co"]:
                del row["co"]
            if not row["fmt"]:
                del row["fmt"]
            if not row["sp"]:
                del row["sp"]
            if not row["th"]:
                del row["th"]
            return row

        keywords_out[key] = {
            "label": label,
            "count": len(deduped),
            "first": min(dates) if dates else "",
            "last": max(dates) if dates else "",
            "by_year": dict(sorted(years.items())),
            "speakers": dict(sp.most_common()),
            "occurrences": [_public_row(o) for o in deduped[:MAX_PER_KEYWORD]],
        }

    # lookup: any casing / alias form → key (includes keyword_aliases.json reverses)
    kw_to_key: dict[str, str] = {k: k for k in keywords_out}
    for key, payload in keywords_out.items():
        kw_to_key[payload["label"].lower()] = key
        kw_to_key[payload["label"]] = key
    try:
        from keyword_normalize import alias_map as _alias_map

        for alias_key, canon in _alias_map().items():
            ck = (canon or "").strip().lower()
            if ck in keywords_out:
                for form in (
                    alias_key,
                    alias_key.lower(),
                    alias_key.upper(),
                    alias_key.title(),
                    canon,
                    canon.lower(),
                ):
                    if form:
                        kw_to_key[form] = ck
    except Exception:
        pass

    out = {
        "version": 1,
        "keywords": keywords_out,
        "kw_to_key": kw_to_key,
    }
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, OUT)
    print(f"wrote {OUT.name}: {len(keywords_out)} keywords")


if __name__ == "__main__":
    main()
