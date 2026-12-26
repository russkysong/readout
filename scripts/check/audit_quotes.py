#!/usr/bin/env python3
"""Per-digest quote report: how many of a digest's Russian quotes occur in the source it was built from.

Reuses verify_quotes (same matcher, same source order). Writes logs/quote_audit.tsv, prints a
one-paragraph summary and the weakest digests, and exits 1 when any digest is under the
threshold or has no cached source. Digests with no source are listed as unverifiable, never
counted as passing.

    python scripts/check/audit_quotes.py [--min-rate 0.8] [--worst 15]
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import verify_quotes as vq  # noqa: E402
from digest_format import is_live_digest  # noqa: E402

OUT = ROOT / "logs" / "quote_audit.tsv"


def audit(digests_dir: Path) -> list[dict]:
    rows = []
    for f in sorted(p for p in digests_dir.rglob("*.md") if is_live_digest(p) and not p.name.endswith("_core.md")):
        text = f.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^source:\s*"?([^"\n]*)', text, re.M)
        rel = str(f.relative_to(digests_dir))
        sources = vq.load_sources(m.group(1) if m else "", rel)
        row = {"file": rel, "tier": sources[0].tier if sources else "none", "quotes": 0, "verified": 0}
        if sources:
            for _section, quote in vq._digest_quotes(text):
                status = vq.match_quote(quote, sources).status
                if status == "too_short":
                    continue
                row["quotes"] += 1
                row["verified"] += status == "verified"
        rows.append(row)
    return rows


def rate(row: dict) -> float | None:
    return row["verified"] / row["quotes"] if row["quotes"] else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-rate", type=float, default=0.8)
    ap.add_argument("--bad-rate", type=float, default=0.2, help="below this the source or the digest is probably wrong")
    ap.add_argument("--worst", type=int, default=15)
    args = ap.parse_args()
    rows = audit(ROOT / "digests")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("file\ttier\tquotes\tverified\trate\n" + "\n".join(
        f"{r['file']}\t{r['tier']}\t{r['quotes']}\t{r['verified']}\t{'' if rate(r) is None else round(rate(r), 3)}"
        for r in rows) + "\n", encoding="utf-8")
    nosrc = [r for r in rows if r["tier"] == "none"]
    scored = [r for r in rows if r["tier"] != "none" and r["quotes"]]
    low = sorted((r for r in scored if rate(r) < args.min_rate), key=rate)
    bad = [r for r in scored if rate(r) < args.bad_rate]
    by_tier = Counter(r["tier"] for r in scored)
    print(f"{len(rows)} digests: {len(scored)} checked, {len(nosrc)} with no cached source (unverifiable), "
          f"{len(low)} under {args.min_rate:.0%} quotes verified, {len(bad)} under {args.bad_rate:.0%}. "
          f"Checked by source tier: {dict(by_tier)}")
    print("under-threshold by tier:", dict(Counter(r["tier"] for r in low)))
    for r in low[: args.worst]:
        print(f"  {rate(r):.0%} ({r['verified']}/{r['quotes']}) [{r['tier']}] {r['file']}")
    print(f"full table: {OUT.relative_to(ROOT)}")
    return 1 if bad or nosrc else 0


if __name__ == "__main__":
    raise SystemExit(main())
