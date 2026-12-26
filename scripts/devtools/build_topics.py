#!/usr/bin/env python3
"""Build topics.json for the in-page keyword wiki.

For every keyword that appears in >=2 digests: embed it (bge-m3 via Ollama),
merge near-identical variants into a canonical topic (cosine >= MERGE), and
compute the term's story — appearances over time, per-year counts, speakers,
and related topics (semantic neighbours in the RELATED band).

Merge is deliberately conservative: short tags embed noisily ("denazification"
~0.76 to "denuclearization"), so only >=0.82 variants merge; 0.60-0.82 become
"related" links instead of wrong merges.

Run:  python3 scripts/devtools/build_topics.py   (from the repo root; needs `ollama pull bge-m3`)
Out:  topics.json (gitignored, regenerable)
"""
import json
import os
import re
import sys
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, for app.py

from app import _load_index  # noqa: E402
from keyword_normalize import bad_merge as _kw_bad_merge  # noqa: E402

MERGE = 0.82       # >= this cosine → same topic (variant/spelling)
RELATED_LO = 0.60  # [LO, MERGE) → shown as a related topic, not merged
MIN_DIGESTS = 2
TOP_RELATED = 8

# Small hand glossary for the acronyms/terms a non-expert reader won't know.
GLOSS = {
    "SVO": "Special Military Operation — Russia's official term for its campaign in Ukraine.",
    "special military operation": "Russia's official term for its campaign in Ukraine.",
    "missile defence": "Anti-ballistic-missile systems (Russian: ПРО); Moscow treats US/NATO deployments near its borders as a strategic threat.",
    "INF Treaty": "Intermediate-Range Nuclear Forces Treaty (1987); the US withdrew in 2019.",
    "multipolarity": "Russia's vision of a world order with several power centres rather than US dominance.",
    "collective West": "Russian shorthand for the US and its allies acting as a bloc.",
    "BRICS": "Brazil, Russia, India, China, South Africa (+ later members) — a non-Western economic grouping.",
    "EAEU": "Eurasian Economic Union — a Russia-led economic bloc.",
    "CSTO": "Collective Security Treaty Organization — a Russia-led military alliance.",
    "OSCE": "Organization for Security and Co-operation in Europe.",
    "denazification": "One of Russia's stated aims for the operation in Ukraine.",
    "Minsk": "The Minsk agreements (2014–15) on the Donbass conflict.",
}


def _bad_merge(a, b):
    """Block morphology traps and known bad geopolitical over-merges."""
    return _kw_bad_merge(a, b)


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "topic"


def embed(texts):
    body = json.dumps({"model": "bge-m3", "input": texts}).encode()
    req = urllib.request.Request("http://localhost:11434/api/embed", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())["embeddings"]


def main():
    items = _load_index()
    # keyword -> list of digest records
    kw_digests = defaultdict(list)
    for it in items:
        for k in set(it["keywords"]):
            kw_digests[k].append(it)
    kws = sorted((k for k, v in kw_digests.items() if len(v) >= MIN_DIGESTS),
                 key=lambda k: -len(kw_digests[k]))
    print(f"{len(kws)} keywords (>= {MIN_DIGESTS} digests)")

    print("embedding…", flush=True)
    E = []
    for i in range(0, len(kws), 64):
        E.extend(embed(kws[i:i + 64]))
    E = np.asarray(E, dtype=np.float32)
    E /= np.linalg.norm(E, axis=1, keepdims=True) + 1e-9
    idx = {k: i for i, k in enumerate(kws)}

    # greedy merge into canonical topics (kws already sorted by frequency desc)
    canon_of = {}                     # keyword -> canonical keyword
    members = defaultdict(list)       # canonical -> [member keywords]
    for k in kws:
        if k in canon_of:
            continue
        canon_of[k] = k
        members[k].append(k)
        sims = E @ E[idx[k]]
        for j in np.where(sims >= MERGE)[0]:
            other = kws[j]
            if other not in canon_of and not _bad_merge(k, other):
                canon_of[other] = k
                members[k].append(other)
    print(f"{len(members)} canonical topics after merge")

    # related: for a canonical, take semantic neighbours in [LO, MERGE), map to
    # THEIR canonical, exclude self, rank by similarity.
    def related_of(canon):
        sims = E @ E[idx[canon]]
        order = np.argsort(-sims)
        out, seen = [], {canon}
        for j in order:
            s = float(sims[j])
            if s >= MERGE:
                continue
            if s < RELATED_LO:
                break
            c = canon_of[kws[j]]
            if c in seen:
                continue
            seen.add(c)
            out.append(c)
            if len(out) >= TOP_RELATED:
                break
        return out

    topics = {}
    kw_to_slug = {}
    for canon, mem in members.items():
        # union of appearances across all member keywords, dedup by digest rel
        seen_rel, apps = set(), []
        for m in mem:
            for it in kw_digests[m]:
                if it["rel"] in seen_rel:
                    continue
                seen_rel.add(it["rel"])
                apps.append({"rel": it["rel"], "date": it["date"],
                             "speaker": _speaker_from(it),
                             "title": it["display_title"]})
        apps.sort(key=lambda a: a["date"])
        years = Counter(a["date"][:4] for a in apps if a["date"])
        sp = Counter(a["speaker"] for a in apps if a["speaker"])
        slug = slugify(canon)
        topics[slug] = {
            "label": canon,
            "aliases": [m for m in mem if m != canon],
            "gloss": GLOSS.get(canon, ""),
            "count": len(apps),
            "first": apps[0]["date"] if apps else "",
            "last": apps[-1]["date"] if apps else "",
            "by_year": dict(sorted(years.items())),
            "speakers": dict(sp.most_common()),
            "related": [slugify(c) for c in related_of(canon)],
            "appearances": apps[:200],
        }
        for m in mem:
            kw_to_slug[m] = slug

    out = {"topics": topics, "kw_to_slug": kw_to_slug}
    dest = Path("topics.json")
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, dest)
    print(f"wrote topics.json: {len(topics)} topics, {len(kw_to_slug)} keyword aliases")


def _speaker_from(it):
    # index items already carry speaker via category prefix; fall back to slug
    c = it.get("category", "")
    for name in ("lavrov", "putin", "zakharova", "mishustin", "nabiullina", "medvedev"):
        if c.startswith(name):
            return name.capitalize()
    return ""


if __name__ == "__main__":
    main()
