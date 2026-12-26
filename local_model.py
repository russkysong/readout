"""Write digests with a model on this computer, through Ollama.

analyzer.py uses this module when READOUT_MODEL names an installed model. Importing it
adjusts digest_pipeline for a small model with a 32k context:
  pool      at most 10 pooled quotes per chunk, so the merge prompt fits
  dedup     a pooled quote cited twice keeps its first use
  quotes    a quote that fails the check gets the official wording, else its line is dropped
  renumber  Russian theme headings 1..n after the merge
  exchange  translation batches are checked against the Russian Q/A turns and retried;
            a batch that runs past its themes is trimmed
  batches   3 themes per translation call
No check is relaxed: every quote that is kept is verbatim source text.
"""
import json
import os
import re
import time
import urllib.request

import digest_pipeline
from bilingual_contract import check_russian_quotes
from digest_format import _parse_exchange_turns, _split_theme_body, extract_ru_quotes, parse_bilingual
from verify_quotes import BLOCKING_STATUSES, expand_omission, restore_partial, widen_verified

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
CHUNK_CHARS = 30_000
CHUNK_OVERLAP = 3_000
KW_LINE_RE = re.compile(r"^\*\*Keywords:\*\*\s*(.+?)\s*$", re.M)
QUOTE_LINE_RE = re.compile(r"^\s*\d+\.\s*[\"«“]")


def _is_blocking(q: dict) -> bool:
    """Same rule as bilingual_contract._check_quotes: a verified quote still blocks
    when it is a sentence fragment or adds ellipses the source lacks."""
    if q["status"] in BLOCKING_STATUSES:
        return True
    return q["status"] == "verified" and (q["added_ellipses"] or q["sentence_bounded"] is False)


def _official_wording(q: dict, source) -> str | None:
    """The source's own whole-sentence passage for a near-miss quote, or None.
    Uses verify_quotes' unambiguous restorers; works only on official_text sources."""
    if q["status"] == "verified":
        found = widen_verified(q["quote"], source)
    elif q["status"] == "partial":
        found = restore_partial(q["quote"], source)
    elif q["status"] == "omission":
        found = expand_omission(q["quote"], source)
    else:
        found = None
    if not found or '"' in found[0]:
        return None
    return found[0]


TRANSLATE_MARKER = "Russian digest to translate:"
PLACEHOLDER_RE = re.compile(r'^(\s*)Qk\s*:\s*["“]?(.+?)["”]?\s*$', re.M)


def number_placeholder_quotes(prompt: str, out: str) -> str:
    """Gemma copies the template's literal `Qk:`; the prompt asks for the same order, so number them in order.
    Only when the counts match exactly; otherwise the pipeline's own check rejects or repairs the output."""
    if TRANSLATE_MARKER not in prompt or not PLACEHOLDER_RE.search(out):
        return out
    ids = re.findall(r"^\[Q(\d+)\]", prompt.split(TRANSLATE_MARKER, 1)[1], re.M)
    if len(ids) != len(PLACEHOLDER_RE.findall(out)):
        return out
    it = iter(ids)
    return PLACEHOLDER_RE.sub(lambda m: f"{m.group(1)}Q{next(it)}: {m.group(2)}", out)


def grounded_keywords(md: str) -> list[str]:
    """Keep only keywords that the English text itself mentions (a small model may copy the prompt's examples)."""
    m = KW_LINE_RE.search(md)
    if not m:
        return []
    rest = (md[:m.start()] + md[m.end():]).lower()
    return [k.strip() for k in m.group(1).split(",") if k.strip() and k.strip().lower() in rest]


def keep_grounded_keywords(md: str) -> str:
    kws = grounded_keywords(md)
    return KW_LINE_RE.sub(lambda _: "**Keywords:** " + ", ".join(kws) if kws else "", md, count=1)


CHUNK_MARKER = "Раздел расшифровки:"  # only in PROMPT_RU_CHUNK


# ── call ────────────────────────────────────────────────────────────────────
def make_call(model):
    def once(prompt, temperature, cap):
        body = json.dumps({"model": model, "prompt": prompt, "stream": False, "think": False,
                           "options": {"num_ctx": 32768, "temperature": temperature,
                                       "num_predict": cap}}).encode()
        req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", body,
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=7200) as r:
            data = json.load(r)
        return data["response"], data.get("done_reason") == "length"

    def call(prompt):
        cap = 6144 if CHUNK_MARKER in prompt else 16384
        try:
            out, capped = once(prompt, 0.2, cap)
        except Exception as exc:  # timeout / connection refused while Ollama restarts
            print(f"   ↻ call failed ({exc}); retrying once in 60s", flush=True)
            time.sleep(60)
            out, capped = once(prompt, 0.5, cap)
        else:
            if capped:
                print(f"   ↻ hit the {cap}-token cap (likely a loop); retrying once", flush=True)
                out, _ = once(prompt, 0.5, cap)
        return number_placeholder_quotes(prompt, out)
    return call


# ── pool trim ───────────────────────────────────────────────────────────────
POOL_PER_SECTION = 10
_orig_pool = digest_pipeline._chunk_quote_pool


def _trimmed_pool(call, header, chunks, source, report):
    sections, pool = _orig_pool(call, header, chunks, source, report)
    out = []
    for sec in sections:
        kept, lines = 0, []
        for line in sec.splitlines():
            ids = [int(x) for x in digest_pipeline._REF_RE.findall(line)]
            if ids:
                if kept >= POOL_PER_SECTION:
                    for i in ids:
                        pool.pop(i, None)
                    continue
                kept += 1
            lines.append(line)
        out.append("\n".join(lines))
    size = sum(len(s) for s in out) + sum(len(q.text) for q in pool.values())
    print(f"   merge input ≈ {size:,} chars, {len(pool)} pooled quotes", flush=True)
    return out, pool


digest_pipeline._chunk_quote_pool = _trimmed_pool
digest_pipeline.TRANSLATE_BATCH_THEMES = 3

# ── dedup ───────────────────────────────────────────────────────────────────
_orig_sub = digest_pipeline._substitute_refs
_LONE_REF = re.compile(r"^\s*\d+\.\s*\[\[Q\d+\]\]\s*$")


def _sub_dedup(ru, pool):
    seen, lines = set(), []
    for line in ru.splitlines():
        ids = [int(x) for x in digest_pipeline._REF_RE.findall(line)]
        if ids and all(i in seen for i in ids) and _LONE_REF.match(line):
            continue
        seen.update(ids)
        lines.append(line)
    return _orig_sub("\n".join(lines), pool)


digest_pipeline._substitute_refs = _sub_dedup


# ── long-path quote fix ─────────────────────────────────────────────────────
def _drop_blocking(ru, rep):
    """Last resort: drop quote lines that still block (e.g. nested «…» inside "…",
    which the checker reads as a fragment however it is restored)."""
    bad = [q["quote"] for q in rep.quotes if _is_blocking(q) and q["quote"]]
    lines = [l for l in ru.splitlines()
             if not (QUOTE_LINE_RE.match(l) and any(b in l for b in bad))]
    print(f"   dropped {len(ru.splitlines()) - len(lines)} more quote line(s) that still blocked", flush=True)
    return "\n".join(lines)


def _fix_long_quotes(ru, rep, source):
    bad = [q for q in rep.quotes if _is_blocking(q)]
    fixes = {q["quote"]: _official_wording(q, source) for q in bad}
    out = []
    for line in ru.splitlines():
        hit = next((q for q in fixes if q and q in line), None)
        if hit is None:
            out.append(line)
        elif fixes[hit]:
            out.append(line.replace(hit, fixes[hit], 1))
    ru2 = "\n".join(out)
    rep2 = check_russian_quotes(ru2, [source])
    if rep2.blocking:
        ru2 = _drop_blocking(ru2, rep2)
        rep2 = check_russian_quotes(ru2, [source])
    restored = sum(1 for v in fixes.values() if v)
    print(f"   restored {restored}, dropped {len(fixes) - restored} unverifiable quote(s) (long path)", flush=True)
    return ru2, rep2


_orig_long = digest_pipeline.generate_russian_long


_RU_HEAD = re.compile(r"^(##\s+(?:Ключевая тема|Тема)\s+)(\d+)(\s*:)", re.M)


def _renumber_ru(ru):
    """The merge sometimes skips or repeats a theme number. Renumber Russian theme headings 1..n in order."""
    counter = iter(range(1, 10_000))
    old = [int(m.group(2)) for m in _RU_HEAD.finditer(ru)]
    ru2 = _RU_HEAD.sub(lambda m: f"{m.group(1)}{next(counter)}{m.group(3)}", ru)
    if old != list(range(1, len(old) + 1)):
        print(f"   renumbered Russian themes {old[:15]} → 1..{len(old)}", flush=True)
    return ru2


def _long_with_fix(call, header, chunks, source):
    ru, rep = _orig_long(call, header, chunks, source)
    ru = _renumber_ru(ru)
    if rep.blocking:
        ru, rep = _fix_long_quotes(ru, rep, source)
    if rep.blocking:
        print("   still blocking after the fix", flush=True)
    return ru, rep


digest_pipeline.generate_russian_long = _long_with_fix

# ── per-batch exchange check ────────────────────────────────────────────────
_RU_ROLES: dict[int, list[str]] = {}
_orig_translate = digest_pipeline.translate_russian
_orig_parse = digest_pipeline._parse_translation


def _translate_with_roles(call, ru, meta):
    themes = parse_bilingual(f"{digest_pipeline.RU_HEADING}\n\n{ru}", clean=False)["ru"]
    _RU_ROLES.clear()
    _RU_ROLES.update({n: [x["role"] for x in th["exchange_turns"]] for n, th in themes.items()})
    return _orig_translate(call, ru, meta)


def _trim_extra_themes(out, expected):
    """gemma sometimes runs past the batch. If the answer starts
    with exactly the expected themes, cut it at the first theme after them."""
    heads = list(digest_pipeline._EN_THEME_RE.finditer(out or ""))
    got = [int(h.group(1)) for h in heads]
    if len(got) > len(expected) and got[:len(expected)] == expected:
        print(f"   ✂ translation ran past batch {expected[0]}–{expected[-1]}; trimmed extra themes", flush=True)
        return out[:heads[len(expected)].start()]
    return out


def _parse_with_roles(out, expected, ids):
    out = _trim_extra_themes(out, expected)
    themes, problems = _orig_parse(out, expected, ids)
    for n, th in themes.items():
        want = _RU_ROLES.get(n, [])
        got = [x["role"] for x in _parse_exchange_turns(_split_theme_body(th["body"])[1])]
        if got != want:
            problems.append(
                f"theme {n}: the Russian has " + ", ".join(f"**{r}:**" for r in want)
                + "; translate it as **Key Exchange:** with exactly those turns in that order"
                if want else f"theme {n}: the Russian has no Key Exchange; do not add one")
    return themes, problems


digest_pipeline.translate_russian = _translate_with_roles
digest_pipeline._parse_translation = _parse_with_roles

# ── single-pass path ────────────────────────────────────────────────────────
_orig_single = digest_pipeline._russian_with_repair


def _restore_or_drop(call, prompt, source):
    """After the pipeline's own repair round, fix each still-blocking quote:
    1. replace it with the official source wording (widen a fragment to whole sentences,
       restore a near-verbatim quote, rejoin an ellipsis-stitched one), else
    2. drop it and flag it for review.
    Every quote that survives is verbatim source text; accepted only if nothing else blocks."""
    ru, report = _orig_single(call, prompt, source)
    if not report.blocking:
        return ru, report
    bad = [q for q in report.quotes if _is_blocking(q)]
    fixes = {q["quote"]: _official_wording(q, source) for q in bad}
    lines = []
    for line in ru.splitlines():
        hit = [q for q in extract_ru_quotes(line) if q in fixes] if QUOTE_LINE_RE.match(line) else []
        if not hit:
            lines.append(line)
        elif fixes[hit[0]]:
            lines.append(line.replace(hit[0], fixes[hit[0]], 1))
        # else: drop the line
    ru2 = "\n".join(lines)
    report2 = check_russian_quotes(ru2, [source])
    if report2.blocking:
        return ru, report
    restored = sum(1 for v in fixes.values() if v)
    dropped = len(fixes) - restored
    for q, v in sorted(fixes.items()):
        report2.add("quote_restored" if v else "quote_dropped", "review", "RU", q[:80])
    print(f"   restored {restored}, dropped {dropped} unverifiable quote(s)", flush=True)
    return ru2, report2


def _single_with_drop(call, prompt, source):
    ru, rep = _restore_or_drop(call, prompt, source)
    if rep.blocking and any(_is_blocking(q) for q in rep.quotes):
        ru = _drop_blocking(ru, rep)
        rep = check_russian_quotes(ru, [source])
    return ru, rep


digest_pipeline._russian_with_repair = _single_with_drop
