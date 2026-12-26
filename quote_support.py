"""Which digest quotes the site may show: those the cached source text supports.

A quote is supported when verify_quotes finds it whole in the source. Captions and ASR also
misspell words («равийского») and keep fillers, so for those tiers only, a quote that differs
from the source by such noise is supported too. Dropped or added words, numbers and negations
never pass. Used by scripts/repair/drop_unsupported_quotes.py.
"""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from multiprocessing import get_context
from pathlib import Path

import transcript_view as tv
import verify_quotes as vq
from digest_format import (_CYRILLIC, _SPEAKER_LINE, _TRANSLATION_LINE, _quote_text,
                           full_edition_path, is_live_digest, parse_bilingual)

NOISY_TIERS = frozenset({"auto_captions", "whisper_asr", "gigaam_asr"})
FILLERS = frozenset({"э", "ээ", "эээ", "эм", "м", "мм", "ну", "вот"})
MIN_WORDS = 5
MIN_SPELLING_RATIO = 0.75
MAX_TYPO_SHARE = 0.15
# One letter group that reverses a word's meaning; a caption typo must not hide it.
_REVERSING = ("не", "ни", "без", "бес", "анти", "контр")
# Proper names and set phrases GigaAM is known to mishear, each checked against its passage.
GIGAAM_MISHEARD = (
    (r"Эль-Да\b", "Эль-Дабаа"), (r"экономической зоне Светского канала", "экономической зоне Суэцкого канала"),
    (r"\bМГТ\b", "МАГАТЭ"), (r"\bАйталы\b", "аятоллы"), (r"\bДКБ\b", "ОДКБ"), (r"\bСиНН\b", "CNN"),
    (r"\bБибиси\b", "BBC"), (r"Генеральный секретарьон\b", "Генеральный секретарь ООН"),
    (r"юридически обязывая соглашения", "юридически обязывающие соглашения"),
    (r"представляющие безразличие расы", "представляющие без различия расы"),
    (r"почти 100 г президентских грантов", "почти 100 президентских грантов"),
    (r"премьер-министра АБ\b", "премьер-министра Абэ"),
    # UN Security Council resolution numbers, read out as two pairs.
    (r"\b(12 44|22 02|22 31|22 53|22 54)\b", lambda m: m.group().replace(" ", "")),
)
# One number or unit written two ways.
_WRITTEN_AS = {"xxi": "21", "млрд": "миллиард", "млн": "миллион", "двух": "2", "два": "2", "две": "2",
               "три": "3", "трех": "3", "тремя": "3", "трем": "3", "четыре": "4", "четырех": "4", "пять": "5",
               "пяти": "5", "шесть": "6", "шести": "6", "семь": "7", "семи": "7", "восемь": "8", "восьми": "8",
               "десять": "10", "десяти": "10", "тысячу": "1000"}
_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:[.\s\u00a0]\d{3})+(?!\d)")
_WORD = re.compile(r"[а-яa-z0-9%$€₽]+")
_HEADER = re.compile(r"^\*\*(?:Key Russian Quotes|Ключевые цитаты):?\*\*:?\s*$")


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("ё", "е"))


def _comparable(text: str) -> list[str]:
    """words(), with each number and unit in one spelling."""
    text = _THOUSANDS.sub(lambda m: re.sub(r"\D", "", m.group()), text).replace("%", " процентов")
    return [re.sub(r"^(миллиард|миллион)(а|ов)$", r"\1", _WRITTEN_AS.get(w, w)) for w in words(text)]


def _same_word(a: str, b: str) -> bool:
    """a and b are one word, spelled differently."""
    if {a, b} == {"не", "ни"}:  # sound alike, both negative
        return True
    if min(len(a), len(b)) < 4 or re.search(r"\d", a + b):
        return False
    if any(a.startswith(p) != b.startswith(p) for p in _REVERSING):
        return False
    if abs(len(a) - len(b)) <= 1 and len(os.path.commonprefix((a, b))) >= max(5, max(len(a), len(b)) - 2):
        return True  # another case ending
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= MIN_SPELLING_RATIO


def _only_noise(quote: list[str], span: list[str]) -> bool:
    typos = 0
    for op, i, j, k, l in SequenceMatcher(None, quote, span, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "insert":  # source-only words: fillers, a false start of the next word, a repeat
            following = span[l] if l < len(span) else ""
            previous = span[k - 1] if k else ""
            if all(w in FILLERS or (following.startswith(w) or w == previous) and not w.isdigit()
                   and w not in ("не", "ни") for w in span[k:l]):
                continue
            return False
        if op == "delete" and all(w in FILLERS for w in quote[i:j]):
            continue
        if op == "delete" or j - i != l - k:
            return False
        if not all(_same_word(a, b) for a, b in zip(quote[i:j], span[k:l])):
            return False
        typos += j - i
    return typos <= max(1, int(len(quote) * MAX_TYPO_SHARE))


class NoisySource:
    def __init__(self, src: vq.SourceText):
        raw = src.raw
        if src.tier == "gigaam_asr":
            for heard, said in GIGAAM_MISHEARD:
                raw = re.sub(heard, said, raw, flags=re.I)
        self.words = _comparable(raw)
        self.at: dict[str, list[int]] = defaultdict(list)
        for i, w in enumerate(self.words):
            self.at[w].append(i)

    def supports(self, quote: str) -> bool:
        q = _comparable(quote)
        if len(q) < MIN_WORDS:
            return False
        starts: Counter = Counter()
        for j, w in enumerate(q):
            hits = self.at.get(w, ())
            if len(hits) <= 200:
                starts.update({(i - j) // 8 for i in hits})
        for bucket, _n in starts.most_common(3):
            lo = max(0, bucket * 8 - 8)
            window = self.words[lo:lo + 2 * len(q) + 24]
            blocks = [b for b in SequenceMatcher(None, q, window, autojunk=False).get_matching_blocks() if b.size]
            if not blocks:
                continue
            # Extend over quote words before the first / after the last exact match.
            first = blocks[0].b - blocks[0].a
            last = blocks[-1].b + blocks[-1].size + len(q) - blocks[-1].a - blocks[-1].size
            if first >= 0 and last <= len(window) and _only_noise(q, window[first:last]):
                return True
        return False


def unsupported(quotes: list[str], sources: list[vq.SourceText]) -> set[str]:
    noisy = [NoisySource(s) for s in sources if s.tier in NOISY_TIERS]
    bad = set()
    for q in dict.fromkeys(quotes):
        nq = vq.norm(q)
        if len(nq) < vq.MIN_QUOTE_CHARS:
            continue
        # The full matcher is slow on misses, so only call it when the text is there.
        if any(nq in s.norm and vq.match_in_source(q, s).status == "verified" for s in sources):
            continue
        if not any(n.supports(q) for n in noisy):
            bad.add(q)
    return bad


def digest_quotes(md: str) -> dict[str, list[str]]:
    secs = parse_bilingual(md, clean=False)
    return {"en": [p["ru"] for t in secs["en"].values() for p in t["quote_pairs"]],
            "ru": [q for t in secs["ru"].values() for q in t["ru_quotes"]]}


# Both halves of the 2021 St Petersburg forum session; each digest quotes the whole session.
OTHER_PART = {"RkvY9gna6BA": "WCRZBS4IP9I", "WCRZBS4IP9I": "RkvY9gna6BA"}


def check_file(path: Path, digests: Path) -> tuple[Path, bool, set[str]]:
    """(path, has a source, quotes the source does not support)."""
    md = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'^source:\s*"?([^"\n]*)', md, re.M)
    rel = str(full_edition_path(path).relative_to(digests))
    sources = vq.load_sources(m.group(1) if m else "", rel)
    if not sources:
        return path, False, set()
    # A recording transcribed only to audit the quotes is still evidence of what was said.
    video = tv.youtube_id_for_digest(m.group(1) if m else "", rel)
    if video and (audit := tv.GIGAAM_CHECK_DIR / f"{video}.txt").is_file():
        sources.append(vq.SourceText.load("gigaam_asr", audit))
    if (part := tv.GIGAAM_DIR / f"{OTHER_PART.get(video)}.txt").is_file():
        sources.append(vq.SourceText.load("gigaam_asr", part))
    q = digest_quotes(md)
    return path, True, unsupported(q["en"] + q["ru"], sources)


def _check(args):
    return check_file(*args)


def check_all(digests: Path, workers: int | None = None) -> list[tuple[Path, bool, set[str]]]:
    files = sorted(p for p in digests.rglob("*.md") if is_live_digest(p))
    workers = workers or max(1, (os.cpu_count() or 2) // 2)
    with get_context("spawn").Pool(workers) as pool:
        return pool.map(_check, [(f, digests) for f in files], chunksize=8)


def drop_quotes(md: str, bad: set[str]) -> str:
    """md without the bad quotes, their translation and speaker lines; lists renumbered."""
    out: list[str] = []
    dropping = False
    number = 0
    for line in md.splitlines():
        s = line.strip()
        if line.startswith("#") or _HEADER.match(s):
            number, dropping = 0, False
        qt = _quote_text(s)
        if qt and _CYRILLIC.search(qt[0]):
            dropping = qt[0] in bad
            if dropping:
                continue
            if re.match(r"\d+\.\s", s):
                number += 1
                line = re.sub(r"^(\s*)\d+\.", rf"\g<1>{number}.", line)
        elif dropping and (_TRANSLATION_LINE.search(s) or _SPEAKER_LINE.match(s)):
            continue
        elif s:
            dropping = False
        out.append(line)
    # An emptied quote header stays: the parser hides whatever follows it, which would
    # otherwise run on into the summary.
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    return text + ("\n" if md.endswith("\n") else "")
