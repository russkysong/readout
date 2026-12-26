#!/usr/bin/env python3
"""Remove digest quotes the cached source does not support (rule: quote_support.py).

Dry run unless --apply. Originals are copied to --backup before the first write. Writes
logs/quote_cleanup.tsv: file, Russian quotes before, after. Digests with no source are untouched.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import quote_support as qs  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup", type=Path, default=ROOT / "output" / "quote_cleanup_backup")
    ap.add_argument("--thin", type=int, default=5, help="list digests left with fewer Russian quotes than this")
    args = ap.parse_args()
    digests = ROOT / "digests"
    rows, uneven = [], []
    results = qs.check_all(digests)
    for path, _has_source, bad in results:
        if not bad:
            continue
        old = path.read_text(encoding="utf-8")
        new = qs.drop_quotes(old, bad)
        before, after = qs.digest_quotes(old), qs.digest_quotes(new)
        left = bad & set(after["en"] + after["ru"])
        if left or any(len(after[k]) != sum(q not in bad for q in before[k]) for k in before):
            print(f"!! not cleanly removable, skipped: {path.relative_to(digests)}")
            continue
        if len(before["en"]) == len(before["ru"]) and len(after["en"]) != len(after["ru"]):
            uneven.append(path)
        rows.append((path, len(before["ru"]) or len(before["en"]), len(after["ru"]) or len(after["en"])))
        if args.apply:
            dest = args.backup / path.relative_to(digests)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
            path.write_text(new, encoding="utf-8")
    full = [r for r in rows if not r[0].name.endswith("_core.md")]
    (ROOT / "logs" / "quote_cleanup.tsv").write_text(
        "file\tbefore\tafter\n" + "".join(f"{p.relative_to(digests)}\t{b}\t{a}\n" for p, b, a in rows), encoding="utf-8")
    print(f"{'cleaned' if args.apply else 'would clean'} {len(full)} digests + {len(rows) - len(full)} short editions; "
          f"Russian quotes {sum(r[1] for r in full)} -> {sum(r[2] for r in full)}; "
          f"no source: {sum(not h for p, h, _ in results if not p.name.endswith('_core.md'))}; "
          f"EN/RU counts now differ: {len(uneven)}")
    thin = sorted((r for r in full if r[2] < args.thin), key=lambda r: r[2])
    print(f"left with fewer than {args.thin} quotes: {len(thin)}")
    for p, b, a in thin:
        print(f"  {b} -> {a}  {p.relative_to(digests)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
