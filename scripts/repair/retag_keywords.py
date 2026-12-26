#!/usr/bin/env python3
"""Rewrite digest keyword tags through keyword_normalize (frontmatter + body).

Idempotent. Does not touch summaries, quotes, or other frontmatter fields.
Run from repo root:  python3 scripts/repair/retag_keywords.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from keyword_normalize import normalize_keywords  # noqa: E402

DIGESTS = ROOT / "digests"
_KW_LINE = re.compile(r"^(\*\*Keywords:\*\*[ \t]*)(.+)$", re.M)
# [ \t]* not \s*: \s* ran past the newline of a YAML block list ("keywords:\n  - ...")
# and rewrote its first item, dropping a closing quote.
_FM_KW = re.compile(r'^(keywords:[ \t]*)(?:"([^"]*)"|([^\n]*))$', re.M)


def _join(tags: list[str]) -> str:
    return ", ".join(tags)


def retag_text(text: str) -> tuple[str, int]:
    """Return (new_text, n_replacements)."""
    n = 0

    def fm_sub(m: re.Match) -> str:
        nonlocal n
        prefix, quoted, bare = m.group(1), m.group(2), m.group(3)
        raw = quoted if quoted is not None else (bare or "")
        tags = [t.strip() for t in raw.split(",") if t.strip()]
        new = normalize_keywords(tags)
        if new == tags:
            return m.group(0)
        n += 1
        joined = _join(new)
        # keep quoting style if original was quoted
        if quoted is not None:
            return f'{prefix}"{joined}"'
        return f"{prefix}{joined}"

    def body_sub(m: re.Match) -> str:
        nonlocal n
        prefix, raw = m.group(1), m.group(2)
        tags = [t.strip() for t in raw.split(",") if t.strip()]
        # strip trailing markdown junk
        tags = [re.sub(r"\*+$", "", t).strip() for t in tags if t.strip()]
        new = normalize_keywords(tags)
        if new == tags:
            return m.group(0)
        n += 1
        return prefix + _join(new)

    out = _FM_KW.sub(fm_sub, text)
    out = _KW_LINE.sub(body_sub, out)
    return out, n


def main() -> None:
    files = sorted(
        f for f in DIGESTS.rglob("*.md")
        if "_replaced" not in str(f) and not f.name.endswith(".pre_parity_regen.md")
    )
    changed_files = 0
    total_edits = 0
    for f in files:
        text = f.read_text(encoding="utf-8")
        new, n = retag_text(text)
        if n and new != text:
            f.write_text(new, encoding="utf-8")
            changed_files += 1
            total_edits += n
    print(f"retag: {changed_files}/{len(files)} files, {total_edits} keyword lines updated")


if __name__ == "__main__":
    main()
