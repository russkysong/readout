#!/usr/bin/env python3
"""Fetch RU captions for a list of video ids into backfill_transcripts/."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from analyzer import get_transcript_text_from_youtube  # noqa: E402

BACKFILL = ROOT / "backfill_transcripts"


def main(ids: list[str]) -> None:
    BACKFILL.mkdir(parents=True, exist_ok=True)
    for vid in ids:
        dest = BACKFILL / f"{vid}.txt"
        if dest.exists() and dest.stat().st_size > 400:
            print(f"have {vid} {dest.stat().st_size}")
            continue
        url = f"https://www.youtube.com/watch?v={vid}"
        try:
            data = get_transcript_text_from_youtube(url)
        except Exception as e:
            print(f"FAIL {vid} {e}")
            continue
        dest.write_text(data.get("text") or "", encoding="utf-8")
        # Read by transcript_view.source_candidates, so captions are not taken for a checked transcript.
        label = {k: data[k] for k in ("source_tier", "transcript_status") if data.get(k)}
        (BACKFILL / f"{vid}.source.json").write_text(json.dumps(label), encoding="utf-8")
        print(f"ok {vid} {len(data.get('text') or '')} {data.get('duration')} "
              f"{data.get('transcript_status') or data.get('source_tier')}")


if __name__ == "__main__":
    main(sys.argv[1:])
