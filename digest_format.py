"""Pure parsing of the bilingual digest Markdown format (no Flask, no I/O).

Shared by app.py (rendering), bilingual_contract.py (validation) and the audit
scripts so every consumer reads themes, exchanges and quotes the same way.

Layout: English section (``## Key Theme N:``) then Russian section
(``# Анализ`` / ``## Ключевая тема N:``). Inside a theme: summary, optional
Key Exchange, then a quote region (Key Russian Quotes / Quote / Цитата lines).
"""
from __future__ import annotations

import re
from pathlib import Path

from gloss_normalize import clean_en_gloss


def is_live_digest(path: Path) -> bool:
    """Exclude saved repair copies from every live archive consumer."""
    return (path.suffix == ".md" and ".pre_" not in path.name
            and not any(p.startswith("_replaced") or p == "archive" for p in path.parts))


def full_edition_path(path: Path) -> Path:
    for suffix in ("_mfa_core.md", "_core.md"):
        if path.name.endswith(suffix):
            return path.with_name(path.name[:-len(suffix)] + ".md")
    return path

_RU_SECTION = re.compile(
    r'^#\s+Анализ(?:\s*\(русский\))?|'
    r'^##\s+(?:Ключевая тема|Тема)\s+1\s*:',
    re.M,
)
_EN_THEME = re.compile(r'^##\s+(?:Key Theme|Theme)\s+(\d+):\s*(.+)$', re.M)
_RU_THEME = re.compile(r'^##\s+(?:Ключевая тема|Тема)\s+(\d+):\s*(.+)$', re.M)
# Quote block markers only — do NOT treat prose that opens with «…» as a quote
# region (common in RU summaries; that wrongly emptied summary_ru in the UI).
_QUOTE_MARK = re.compile(
    r'^\s*(?:\*\*(?:Key Russian Quotes|Quote|Цитата|Ключевые цитаты)'
    r'|(?:\d+\.\s+)["«“])',
    re.M,
)
_OPEN_QUOTES = '"«“„'
_CLOSE_QUOTES = '"»”“'
# A quoted item line: optional "N." or **Quote:** / **Цитата:** label, then text
# wrapped in one pair of outer quote marks. Inner «…» / „…“ stay part of the text.
_QUOTE_LINE = re.compile(
    r'^\s*(?:\d+\.\s*|\*\*(?:Quote|Цитата|Russian Quote):\*\*\s*)?'
    r'[' + _OPEN_QUOTES + r'](.+)$'
)
_TRANSLATION_LINE = re.compile(r'\*\*Translation:\*\*\s*(.+?)\s*$')
# Who said the quote, when it is not the digest's principal speaker (joint
# press conferences, meetings): a line after the quote or its translation.
_SPEAKER_LINE = re.compile(r'^\*\*(?:Speaker|Говорит):\*\*\s*(.+?)\s*$')
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def _clean_summary(s: str) -> str:
    """Drop leaked prompt lines (ПОЗИЦИЯ/PERSPECTIVE) and strip bold markup."""
    lines = [ln for ln in s.splitlines()
             if not re.match(r'^\s*(ПОЗИЦИЯ|PERSPECTIVE)\b', ln)
             and not re.match(r'^\s*\*\*Keywords:\*\*', ln)]
    return re.sub(r'\*\*(.+?)\*\*', r'\1', "\n".join(lines)).strip()


def _strip_outer_quotes(s: str) -> str:
    s = s.strip()
    if s and s[0] in _OPEN_QUOTES:
        s = s[1:]
    if s and s[-1] in _CLOSE_QUOTES:
        s = s[:-1]
    return s.strip()


def _quote_text(line: str) -> tuple[str, str] | None:
    """Return (quote, trailing) for a quoted item line, else None.

    The closing mark is the LAST outer quote mark on the line, so nested
    «…» inside a quote no longer truncates it. ``trailing`` is anything after
    the closing mark (e.g. an inline ``→ English`` gloss)."""
    m = _QUOTE_LINE.match(line)
    if not m:
        return None
    rest = m.group(1)
    arrow = rest.find("→")
    head, tail = (rest[:arrow], rest[arrow + 1:]) if arrow >= 0 else (rest, "")
    head = head.rstrip()
    end = max(head.rfind(c) for c in _CLOSE_QUOTES)
    if end <= 0:
        return head.strip(), tail.strip()
    return head[:end].strip(), (head[end + 1:] + (" " + tail if tail else "")).strip()


def extract_quote_pairs(region: str, clean: bool = True) -> list[dict]:
    """Pair each verbatim Russian quote with its English translation (both formats).

    Pairing is sequential (pending RU → next Translation), not a blind zip of
    two lists — orphan quotes or extra quoted fragments no longer misalign pairs.
    A Russian quote with no Translation is returned with ``en`` = "".

    With ``clean`` the EN side is run through clean_en_gloss so analyst
    footnotes (proverb notes, [signaling…], *(as cited)*) are not shown as part
    of the translation; validation passes ``clean=False`` to see the raw gloss.
    """
    pairs: list[dict] = []
    pending_ru: str | None = None

    def flush():
        nonlocal pending_ru
        if pending_ru is not None:
            pairs.append({"ru": pending_ru, "en": ""})
            pending_ru = None

    for raw in region.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        ms = _SPEAKER_LINE.match(ln)
        if ms:
            flush()
            if pairs:
                pairs[-1]["speaker"] = ms.group(1)
            continue
        mt = _TRANSLATION_LINE.search(ln)
        if mt:
            if pending_ru is not None:
                gloss = _strip_outer_quotes(mt.group(1))
                pairs.append({"ru": pending_ru, "en": clean_en_gloss(gloss) if clean else gloss})
                pending_ru = None
            continue
        qt = _quote_text(ln)
        if not qt or not _CYRILLIC.search(qt[0]):
            continue
        flush()
        quote, trailing = qt
        if trailing:
            gloss = _strip_outer_quotes(trailing)
            pairs.append({"ru": quote, "en": clean_en_gloss(gloss) if clean else gloss})
        else:
            pending_ru = quote
    flush()
    return pairs


def _extract_quotes(region: str) -> list:
    """Display pairs only: quotes that have an English translation."""
    return [p for p in extract_quote_pairs(region) if p["en"]]


def extract_ru_quotes(region: str) -> list[str]:
    """Russian quotes listed in a Russian-section theme (numbered or **Цитата:**)."""
    out = []
    for raw in region.splitlines():
        qt = _quote_text(raw.strip())
        if qt and _CYRILLIC.search(qt[0]):
            out.append(qt[0])
    return out


_EXCHANGE = re.compile(r'^\s*\*\*(?:Key Exchange|Ключевой обмен):?\*\*', re.M)
# After ** strip: "Q: …" / "A: …" or RU "В: …" / "О: …"
_EXCHANGE_TURN = re.compile(
    r'^\s*(?:\*\*)?(Q|A|В|О)(?:\*\*)?\s*:\s*(.*)$',
    re.I,
)
_ROLE_NORM = {"q": "Q", "a": "A", "в": "Q", "о": "A"}


def _parse_exchange_turns(text: str) -> list[dict]:
    """Split a Key Exchange blob into [{role, text}, …] (role is Q or A)."""
    if not (text or "").strip():
        return []
    turns: list[dict] = []
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        m = _EXCHANGE_TURN.match(ln)
        if m:
            role = _ROLE_NORM.get(m.group(1).lower(), m.group(1).upper())
            turns.append({"role": role, "text": m.group(2).strip()})
        elif turns:
            turns[-1]["text"] = (turns[-1]["text"] + " " + ln).strip()
        else:
            turns.append({"role": "A", "text": ln})
    return turns


def _split_theme_body(block: str):
    """Return (summary, exchange, quote_region). The Key Exchange Q&A block is
    separated out so it doesn't run on inside the summary paragraph."""
    m = _QUOTE_MARK.search(block)
    head, qregion = (block, "") if not m else (block[:m.start()], block[m.start():])
    x = _EXCHANGE.search(head)
    exchange = ""
    if x:
        exchange = _clean_summary(head[x.end():])
        head = head[:x.start()]
    return _clean_summary(head), exchange, qregion


def _parse_section(part: str, theme_re):
    part = re.sub(r"\n---\s*\Z", "", part)
    out = {}
    ms = list(theme_re.finditer(part))
    for i, mt in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(part)
        out[int(mt.group(1))] = (mt.group(2).strip(), part[mt.end():end])
    return out


def split_language_sections(body: str) -> tuple[str, str]:
    """(english_part, russian_part); russian_part is "" when absent."""
    m = _RU_SECTION.search(body)
    return (body[:m.start()], body[m.start():]) if m else (body, "")


def _section_themes(part: str, theme_re, clean: bool) -> dict[int, dict]:
    themes = {}
    for n, (title, block) in _parse_section(part, theme_re).items():
        summary, exchange, qregion = _split_theme_body(block)
        themes[n] = {
            "n": n,
            "title": title,
            "summary": summary,
            "exchange": exchange,
            "exchange_turns": _parse_exchange_turns(exchange),
            "quote_pairs": extract_quote_pairs(qregion, clean=clean),
            "ru_quotes": extract_ru_quotes(qregion),
        }
    return themes


def parse_bilingual(body: str, clean: bool = True) -> dict:
    """Both language sections as {"en": {n: theme}, "ru": {n: theme}}.

    No cross-language pairing happens here: consumers decide whether the two
    sections correspond. EN themes carry ``quote_pairs`` (RU quote + EN gloss);
    RU themes carry ``ru_quotes`` (the Russian-section quote list)."""
    en_part, ru_part = split_language_sections(body)
    return {
        "en": _section_themes(en_part, _EN_THEME, clean),
        "ru": _section_themes(ru_part, _RU_THEME, clean),
    }


def theme_numbers_aligned(sections: dict) -> bool:
    """True when the RU section is absent or uses exactly the EN theme numbers.

    This is a structural screen of theme numbering."""
    en, ru = set(sections["en"]), set(sections["ru"])
    return not ru or en == ru
