#!/usr/bin/env python3
"""Verify digest Russian quotations against their cached Russian source text.

Read-only. Every digest (mfa_, midru_, kremlin_) is checked against the best
cached source for its event (official stenogram first, then captions / ASR —
see transcript_view.source_candidates). A quotation is only "verified" when
the WHOLE quote occurs contiguously in the source.

Normalization is deliberately conservative: casefold, ё→е, and drop
whitespace + punctuation (captions have arbitrary spacing and no punctuation).
Letters AND digits are kept, so altered numbers do not verify.

Match statuses (match_quote):
  verified      whole quote contiguous in the source (locator recorded)
  omission      elided quote whose fragments occur in order but NOT adjacent —
                text was left out between them
  out_of_order  elided quote whose fragments all occur, but not in quote order
  partial       substantial overlap only — never verified; blocks new digests
  unsupported   no adequate match
  too_short     under MIN_QUOTE_CHARS letters; too short to locate reliably

Output: counts by status × source tier, and a per-quote worklist of every
non-verified quote (quote_misses_worklist.txt). Exit 1 if any quote is
omission / out_of_order / unsupported.
"""
from __future__ import annotations

import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

QUOTE_RE = re.compile(r'\*\*Quote:\*\*\s*"([^"]*)"', re.S)
ELLIPSIS_RE = re.compile(r"\.\.\.|…")
MIN_QUOTE_CHARS = 12      # normalized letters/digits; shorter quotes match by accident
PARTIAL_MIN_COVERAGE = 0.6  # share of quote chars found in one source window
ANCHOR_LEN = 16           # k-gram length used to locate a candidate window
SENTENCE_END = ".!?…"
BLOCKING_STATUSES = frozenset({"omission", "out_of_order", "unsupported", "partial"})
EXPANSION_MAX_CHARS = 600
EXPANSION_MAX_RATIO = 3.0
RESTORE_MIN_COVERAGE = 0.85  # near-verbatim quotes restored to official wording only above this
RESTORE_MAX_GAP = 20         # normalized chars between matching blocks of one restored passage
_NUMBER_RE = re.compile(r"[+−-]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|\d{1,3}(?:,\d{3})+(?!\d)|\d+(?:[.,]\d+)?)")


def numbers(text: str, *, language: str = "en") -> list[str]:
    """Numeric tokens with grouping and RU/EN decimal formatting normalized."""
    out = []
    for raw in _NUMBER_RE.findall(text or ""):
        compact = re.sub(r"[ \u00a0\u202f]", "", raw).replace("−", "-")
        if language == "en" and re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+", compact):
            compact = compact.replace(",", "")
        out.append(compact.replace(",", "."))
    return sorted(out)


def _ellipsis_positions(text: str) -> Counter:
    return Counter(len(norm(text[:m.start()])) for m in ELLIPSIS_RE.finditer(text))


def norm(s: str) -> str:
    """Casefolded letters and digits only (ё→е); whitespace and punctuation dropped."""
    return re.sub(r"[^а-яa-z0-9%$€₽]", "", s.casefold().replace("ё", "е"))


def norm_with_map(s: str) -> tuple[str, list[int]]:
    """norm(s) plus, for each normalized char, its index in the raw string."""
    chars, idx = [], []
    for i, ch in enumerate(s.casefold().replace("ё", "е")):
        if re.match(r"[а-яa-z0-9%$€₽]", ch):
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx


@dataclass
class SourceText:
    tier: str
    path: str
    raw: str
    norm: str
    index: list[int]
    version: str  # sha256 prefix of the file content

    @classmethod
    def load(cls, tier: str, path: Path) -> "SourceText":
        return cls.from_text(tier, str(path), path.read_text(encoding="utf-8", errors="replace"))

    @classmethod
    def from_text(cls, tier: str, label: str, raw: str) -> "SourceText":
        n, idx = norm_with_map(raw)
        return cls(tier, label, raw, n, idx,
                   hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12])


@dataclass
class QuoteMatch:
    status: str
    tier: str = ""
    path: str = ""
    version: str = ""
    start: int = -1          # raw-source char offsets of the match [start, end)
    end: int = -1
    occurrences: int = 0
    coverage: float = 0.0
    added_ellipses: int = 0  # ellipses in the quote that the source span lacks
    sentence_bounded: bool | None = None  # only judged for punctuated official text
    detail: str = ""

    @property
    def locator(self) -> str:
        return f"{self.path}@{self.version}:{self.start}-{self.end}" if self.start >= 0 else ""


def _raw_span(src: SourceText, npos: int, nlen: int) -> tuple[int, int]:
    return src.index[npos], src.index[npos + nlen - 1] + 1


def _sentence_bounded(raw: str, start: int, end: int) -> bool:
    """True when [start, end) begins and ends on sentence boundaries."""
    before = raw[:start].rstrip(" \t«\"“„(")
    after = raw[end:].lstrip(" \t»\"”)")
    starts = not before or before[-1] in SENTENCE_END + "\n"
    if not starts:
        starts = bool(re.search(r"(?:^|[\n.!?])\s*(?:(?:[А-ЯЁ]\.\s*){1,2}[А-ЯЁ][а-яё-]+|Вопрос(?:\s*\([^)]*\))?|Ответ)\s*:\s*$", before))
    ends = not after or after[0] in SENTENCE_END + "\n"
    return starts and ends


def _ordered_segments(segs: list[str], ns: str) -> tuple[bool, list[int]]:
    """Find segs left to right; return (all_found_in_order, gap sizes)."""
    cursor, gaps, prev_end = 0, [], None
    for s in segs:
        p = ns.find(s, cursor)
        if p < 0:
            return False, []
        if prev_end is not None:
            gaps.append(p - prev_end)
        prev_end = cursor = p + len(s)
    return True, gaps


def _coverage(nq: str, ns: str) -> float:
    """Best share of quote chars matched inside one source window near an anchor."""
    anchors = [ns.find(nq[i:i + ANCHOR_LEN]) for i in range(0, max(1, len(nq) - ANCHOR_LEN + 1), ANCHOR_LEN // 2)]
    anchors = [a for a in anchors if a >= 0]
    best = 0.0
    for a in sorted(set(anchors))[:8]:
        lo = max(0, a - len(nq))
        window = ns[lo:a + 2 * len(nq)]
        blocks = SequenceMatcher(None, nq, window, autojunk=False).get_matching_blocks()
        best = max(best, sum(b.size for b in blocks) / len(nq))
    return best


def match_in_source(quote: str, src: SourceText) -> QuoteMatch:
    nq = norm(quote)
    base = dict(tier=src.tier, path=src.path, version=src.version)
    if len(nq) < MIN_QUOTE_CHARS:
        return QuoteMatch("too_short", **base)
    pos = src.norm.find(nq)
    while pos >= 0:
        start, end = _raw_span(src, pos, len(nq))
        span = src.raw[start:end]
        split_number = ((src.raw[start].isdigit() and start > 0
                         and (src.raw[start - 1].isdigit() or src.raw[start - 1] in "−-+%$€₽"
                              or re.search(r"\d[.,]$", src.raw[:start])))
                        or (src.raw[end - 1].isdigit() and end < len(src.raw)
                            and (src.raw[end].isdigit() or src.raw[end] in "%$€₽" or re.match(r"[.,]\d", src.raw[end:]))))
        if split_number or numbers(quote, language="ru") != numbers(span, language="ru"):
            pos = src.norm.find(nq, pos + 1)
            continue
        # Include adjacent punctuation: a source-final ellipsis lies beyond the
        # last normalized letter. Compare positions, not just total dot counts.
        left, right = start, end
        while left > 0 and not src.raw[left - 1].isalnum() and src.raw[left - 1] != "\n":
            left -= 1
        while right < len(src.raw) and not src.raw[right].isalnum() and src.raw[right] != "\n":
            right += 1
        added = sum((_ellipsis_positions(quote) - _ellipsis_positions(src.raw[left:right])).values())
        bounded = _sentence_bounded(src.raw, start, end) if src.tier == "official_text" else None
        return QuoteMatch("verified", start=start, end=end, occurrences=src.norm.count(nq),
                          coverage=1.0, added_ellipses=added, sentence_bounded=bounded, **base)
    if ELLIPSIS_RE.search(quote):
        segs = [norm(s) for s in ELLIPSIS_RE.split(quote)]
        segs = [s for s in segs if s]
        if len(segs) > 1 and all(s in src.norm for s in segs):
            in_order, gaps = _ordered_segments(segs, src.norm)
            if in_order:
                return QuoteMatch("omission", coverage=1.0,
                                  detail=f"fragments in order, gaps={gaps}", **base)
            return QuoteMatch("out_of_order", coverage=1.0,
                              detail="fragments present but not in quote order", **base)
    cov = _coverage(nq, src.norm)
    status = "partial" if cov >= PARTIAL_MIN_COVERAGE else "unsupported"
    return QuoteMatch(status, coverage=round(cov, 3), **base)


def expand_omission(quote: str, src: SourceText) -> tuple[str, str] | None:
    """The contiguous official passage a stitched quote was cut from, or None.

    Only unambiguous cases: official text, every fragment occurs exactly once and
    in order, the passage stays inside one paragraph, and once widened to sentence
    boundaries it is at most EXPANSION_MAX_CHARS and EXPANSION_MAX_RATIO x the quote.
    Returns (passage, locator)."""
    if src.tier != "official_text":
        return None
    segs = [s for s in (norm(x) for x in ELLIPSIS_RE.split(quote)) if s]
    if len(segs) < 2 or any(src.norm.count(s) != 1 for s in segs):
        return None
    starts = [src.norm.find(s) for s in segs]
    if starts != sorted(starts):
        return None
    start, _ = _raw_span(src, starts[0], len(segs[0]))
    _, end = _raw_span(src, starts[-1], len(segs[-1]))
    return _sentence_passage(src, start, end, len(quote))


_SPEAKER_LABEL_RE = re.compile(r"\s*(?:(?:[А-ЯЁ]\.\s*){1,2}[А-ЯЁ][а-яё-]+|Вопрос(?:\s*\([^)]*\))?|Ответ)\s*:\s*")


def _ends_sentence(raw: str, i: int) -> bool:
    """raw[i] closes a sentence (initials such as «Д.Трамп» and «2025 г. в» do not)."""
    if raw[i] not in SENTENCE_END:
        return False
    if raw[i] != ".":
        return True
    nxt = raw[i + 1:i + 3].lstrip(" \u00a0»\"”)")[:1]
    if raw[i + 1:i + 2].isalpha() or (nxt and (nxt.islower() or nxt.isdigit() or nxt in ",;:")):
        return False
    return not (i > 0 and raw[i - 1].isupper() and (i < 2 or not raw[i - 2].isalpha()))


def _sentence_passage(src: SourceText, start: int, end: int, quote_len: int) -> tuple[str, str] | None:
    """Widen raw [start, end) to whole sentences inside one paragraph, within the expansion limits."""
    first = start
    while start > 0 and src.raw[start - 1] != "\n" and not _ends_sentence(src.raw, start - 1):
        start -= 1
    label = _SPEAKER_LABEL_RE.match(src.raw, start, first)
    if label:
        start = label.end()
    while end < len(src.raw) and src.raw[end] != "\n" and not _ends_sentence(src.raw, end - 1):
        end += 1
    while end < len(src.raw) and src.raw[end] in "»”\"" and src.raw[start:end].count("«") > src.raw[start:end].count("»"):
        end += 1
    passage = src.raw[start:end].strip()
    if ("\n" in passage or len(passage) > EXPANSION_MAX_CHARS
            or len(passage) > EXPANSION_MAX_RATIO * max(quote_len, 1)):
        return None
    lead = len(src.raw[start:end]) - len(src.raw[start:end].lstrip())
    return passage, f"{src.path}@{src.version}:{start + lead}-{start + lead + len(passage)}"


def widen_verified(quote: str, src: SourceText) -> tuple[str, str] | None:
    """Whole-sentence official passage for a verified fragment or a quote with added ellipses."""
    if src.tier != "official_text":
        return None
    m = match_in_source(quote, src)
    if m.status != "verified" or m.occurrences != 1:
        return None
    return _sentence_passage(src, m.start, m.end, len(quote))


def restore_partial(quote: str, src: SourceText) -> tuple[str, str, float] | None:
    """Official wording for a near-verbatim quote: (passage, locator, coverage), or None.

    Only when every anchor of the quote lands in one source window (unambiguous)
    and that window covers at least RESTORE_MIN_COVERAGE of the quote."""
    if src.tier != "official_text":
        return None
    nq = norm(quote)
    if len(nq) < MIN_QUOTE_CHARS:
        return None
    anchors = []
    for i in range(0, max(1, len(nq) - ANCHOR_LEN + 1), ANCHOR_LEN // 2):
        k = nq[i:i + ANCHOR_LEN]
        if src.norm.count(k) > 1:
            return None
        p = src.norm.find(k)
        if p >= 0:
            anchors.append(p - i)
    if not anchors or max(anchors) - min(anchors) > len(nq):
        return None
    lo = max(0, min(anchors) - len(nq) // 2)
    window = src.norm[lo:max(anchors) + len(nq) + len(nq) // 2]
    blocks = [b for b in SequenceMatcher(None, nq, window, autojunk=False).get_matching_blocks() if b.size >= 4]
    clusters: list[list] = []
    for b in blocks:
        if clusters and b.b - (clusters[-1][-1].b + clusters[-1][-1].size) <= RESTORE_MAX_GAP:
            clusters[-1].append(b)
        else:
            clusters.append([b])
    blocks = max(clusters, key=lambda c: sum(b.size for b in c), default=[])
    coverage = sum(b.size for b in blocks) / len(nq)
    if coverage < RESTORE_MIN_COVERAGE:
        return None
    nstart, nend = lo + blocks[0].b, lo + blocks[-1].b + blocks[-1].size
    start, end = _raw_span(src, nstart, nend - nstart)
    found = _sentence_passage(src, start, end, len(quote))
    return (found[0], found[1], round(coverage, 3)) if found else None


_STATUS_RANK = {"verified": 0, "partial": 1, "omission": 2, "out_of_order": 3,
                "too_short": 4, "unsupported": 5}


def match_quote(quote: str, sources: list[SourceText]) -> QuoteMatch:
    """Best match across sources (listed best tier first). A verified match in
    an earlier (more authoritative) source wins; otherwise the least severe."""
    if not sources:
        return QuoteMatch("no_source")
    best = None
    for src in sources:
        m = match_in_source(quote, src)
        if m.status == "verified":
            return m
        if best is None or _STATUS_RANK[m.status] < _STATUS_RANK[best.status]:
            best = m
    return best


def load_sources(source_url: str, rel: str) -> list[SourceText]:
    from transcript_view import source_candidates
    return [SourceText.load(tier, p) for tier, p in source_candidates(source_url, rel)]


# Key Russian Quotes block → its numbered items. SEC grabs the block body up to
# the next ## heading or the next KRQ header; QL pulls each "N. \"...\"" item.
SEC_RE = re.compile(r'\*\*Key Russian Quotes:\*\*\s*(.*?)(?=\n## |\n\*\*Key Russian Quotes|\Z)', re.S)
KRQ_RE = re.compile(r'^\s*\d+\.\s*"([^"]+)"', re.M)


def extract_quotes(md: str) -> list[tuple[str, str]]:
    """Every verbatim-quote slot in a digest, as (kind, quote): **Quote:** lines
    plus the numbered items under each **Key Russian Quotes:** block. Shared by
    verify_quotes and find_fabrications so both audit the SAME population — no
    more Quote-only (verify_quotes) vs Quote+KRQ (find_fabrications) divergence."""
    out = [("Quote", q) for q in QUOTE_RE.findall(md)]
    for sec in SEC_RE.findall(md):
        out += [("KRQ", q) for q in KRQ_RE.findall(sec)]
    return out


def _digest_quotes(md: str) -> list[tuple[str, str]]:
    """(section, quote) for both language sections, via the shared parser."""
    from digest_format import parse_bilingual
    secs = parse_bilingual(md, clean=False)
    out = [("EN", p["ru"]) for t in secs["en"].values() for p in t["quote_pairs"]]
    out += [("RU", q) for t in secs["ru"].values() for q in t["ru_quotes"]]
    return out


def main() -> int:
    from digest_format import is_live_digest
    files = sorted(p for p in Path("digests").rglob("*.md") if is_live_digest(p))
    counts: Counter = Counter()
    worklist: list[str] = []
    no_source = 0
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^source:\s*"?([^"\n]*)', text, re.M)
        rel = str(f.relative_to("digests"))
        sources = load_sources(m.group(1) if m else "", rel)
        if not sources:
            no_source += 1
            continue
        for section, q in _digest_quotes(text):
            r = match_quote(q, sources)
            counts[(r.status, r.tier)] += 1
            if r.status != "verified":
                worklist.append(f"{rel}\t{section}\t{r.status}\t{r.tier}\t{r.coverage}\t{r.detail}\t{q}")
    print("=== QUOTATION VERIFICATION (whole-quote contiguous match) ===")
    print(f"files: {len(files)} | files with no cached source: {no_source}")
    for (status, tier), n in sorted(counts.items(), key=lambda kv: (_STATUS_RANK.get(kv[0][0], 9), kv[0][1])):
        print(f"  {status:13s} {tier:24s} {n}")
    Path("quote_misses_worklist.txt").write_text(
        "file\tsection\tstatus\ttier\tcoverage\tdetail\tquote\n" + "\n".join(worklist) + "\n",
        encoding="utf-8")
    print(f"worklist written: quote_misses_worklist.txt ({len(worklist)} non-verified quotes)")
    return 1 if any(s in BLOCKING_STATUSES for s, _ in counts) else 0


if __name__ == "__main__":
    sys.exit(main())
