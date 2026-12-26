"""Strip analyst addenda from English quote glosses so EN is not inflated vs RU.

Display-time cleanup for **Translation:** lines and structured quote pairs.
Does not re-translate; only removes non-translation footnotes and meta notes.
"""
from __future__ import annotations

import re

# Optional junk after a stripped note (period, quotes, spaces)
_TAIL = r"[.!?,;:\"'»\s]*"

# Leading analyst frames that are not spoken English
_LEADING = [
    re.compile(r"^\s*\[The suggestion:\]\s*", re.I),
    re.compile(r"^\s*\[(?:Note|Editor|Analysis|Commentary):\s*[^\]]*\]\s*", re.I),
    re.compile(r"^\s*\((?:note|editor|analysis):\s*[^)]*\)\s*", re.I),
]

_TRAILING = [
    # *(proverb…)* / *(the quiet withdrawal…)* / *(Biden, as cited)*
    # allow trailing punct after the closing *
    re.compile(rf"\s*\*\([^)]{{3,200}}\)\*{_TAIL}$"),
    # [signaling…] [from the journalist's question…]
    re.compile(
        rf"\s*\[[^\]]{{0,120}}(?:"
        rf"signaling|signalling|note|framing|literally|proverb|"
        rf"from the journalist|included as|emphasis|i\.e\."
        rf")[^\]]{{0,120}}\]{_TAIL}$",
        re.I,
    ),
    # (proverb: …) (literally …) (pulling the wool…) (in the sense of …)
    re.compile(
        rf"\s*\((?:"
        rf"proverb|a Russian proverb|literally|i\.e\.|meaning|"
        rf"in the sense of|pulling the wool|Russian proverb|"
        rf"or\s+[\"']|"
        rf"[^)]{{0,40}}\bas cited\b|"
        rf"[^)]{{0,40}}\bper Lavrov\b|"
        rf"interviewer|"
        rf"Medvedev rejects|"
        rf"follows immediately|"
        rf"the quiet withdrawal|"
        rf"the concessive opening"
        rf")[^)]{{0,200}}\){_TAIL}$",
        re.I,
    ),
    # Double-gloss idiom: ...ears" (plain-English restatement).
    # After a closing quote (or mid-string quote), a trailing parenthetical
    # that restates the idiom in English.
    re.compile(
        rf'(?<=["\'»])\s*\([^)]{{8,120}}\){_TAIL}$'
    ),
    # Same without lookbehind if quote was already stripped: sentence + (gloss).
    # Only when paren looks like an English explanation (contains common words).
    re.compile(
        rf"\s+\((?:"
        rf"[^)]{{0,80}}\b(?:wool|proverb|literally|meaning|sense|idiom|"
        rf"expression|figuratively|i\.e\.)\b[^)]{{0,80}}"
        rf")\){_TAIL}$",
        re.I,
    ),
]


def clean_en_gloss(en: str) -> str:
    """Return EN translation without analyst footnotes / meta brackets."""
    if not en:
        return en
    s = en.strip().strip('"').strip()
    for rx in _LEADING:
        s = rx.sub("", s).lstrip()
    # repeat until stable (stacked notes)
    for _ in range(6):
        prev = s
        for rx in _TRAILING:
            s = rx.sub("", s).rstrip()
        # dangling quotes left after cutting a note that followed a quote
        s = re.sub(r'["\'»]+$', "", s).rstrip()
        s = s.rstrip(" \t")
        if s == prev:
            break
    return s.strip()


def has_analyst_addendum(en: str) -> bool:
    """True if clean_en_gloss would remove something material."""
    if not en:
        return False
    return clean_en_gloss(en) != en.strip().strip('"').strip()
