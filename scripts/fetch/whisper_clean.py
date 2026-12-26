#!/usr/bin/env python3
"""Keep only the stretches of a held Whisper transcript that the decoder was sure of.

Interpreted talks put foreign speech under a Russian-only decoder, so some intervals come out
as invented text. This drops those intervals (the same signals the screen uses) and joins what
is left, with a marker where speech was cut. Nothing is rewritten or guessed. A transcript is
released to .cache_whisper only when most of the recording survives.

    python scripts/fetch/whisper_clean.py VID [VID ...]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "fetch"))

import transcript_view as tv  # noqa: E402
import whisper_transcribe as wt  # noqa: E402

MIN_KEPT_SHARE = 0.50  # the rest is mostly foreign-language speech the Russian decoder cannot read
CUT_MARKER = "[пропуск: речь не разобрана]"


def split_segments(segments: list[dict]) -> tuple[list[dict], list[dict]]:
    """(kept, dropped) by the screen's own per-segment signals."""
    flagged = {(s["start"], s["end"])
               for s in wt.coverage_check(segments, 0.0, strict=False)["suspect_intervals"]}
    kept, dropped = [], []
    for seg in segments:
        key = (round(seg["start"], 1), round(seg["end"], 1))
        (dropped if key in flagged or not seg["text"].strip() else kept).append(seg)
    return kept, dropped


def build_text(kept: list[dict], dropped: list[dict]) -> str:
    """Paragraphs of kept speech; a cut marker where a dropped stretch of real length sat between."""
    out, current, last_end = [], [], None
    cuts = sorted((d["start"], d["end"]) for d in dropped if d["text"].strip())
    for seg in kept:
        text = seg["text"].strip()
        cut = last_end is not None and any(last_end - 0.05 <= a and b <= seg["start"] + 0.05 and b - a >= 2 for a, b in cuts)
        gap = last_end is not None and seg["start"] - last_end > wt.PARAGRAPH_GAP_SECONDS
        if current and (cut or gap or sum(len(t) for t in current) > wt.PARAGRAPH_MAX_CHARS):
            out.append(" ".join(current))
            current = []
            if cut:
                out.append(CUT_MARKER)
        current.append(text)
        last_end = seg["end"]
    if current:
        out.append(" ".join(current))
    return "\n\n".join(out) + "\n"


def kept_share(kept: list[dict], audio_seconds: float) -> float:
    return sum(s["end"] - s["start"] for s in kept) / max(audio_seconds, 1.0)


def clean(vid: str) -> bool:
    src = wt.REVIEW_DIR
    meta = json.loads((src / f"{vid}.json").read_text(encoding="utf-8"))
    segments = json.loads((src / f"{vid}.segments.json").read_text(encoding="utf-8"))
    kept, dropped = split_segments(segments)
    share = kept_share(kept, meta["audio_seconds"])
    text = build_text(kept, dropped)
    ok = share >= MIN_KEPT_SHARE and not tv.whisper_repeated_share(text) > wt.NO_CAPTION_MAX_REPEATED_SHARE
    print(f"{vid}: kept {share:.0%} of {meta['audio_seconds'] / 60:.0f} min "
          f"({len(kept)} of {len(segments)} segments) → {'released' if ok else 'still held'}")
    if not ok:
        return False
    tv.WHISPER_DIR.mkdir(parents=True, exist_ok=True)
    (tv.WHISPER_DIR / f"{vid}.txt").write_text(text, encoding="utf-8")
    (tv.WHISPER_DIR / f"{vid}.segments.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    meta.update({"cleaned": {"created": time.strftime("%Y-%m-%d %H:%M:%S"), "kept_share": round(share, 3),
                             "dropped_segments": len(dropped), "min_kept_share": MIN_KEPT_SHARE,
                             "note": "decoder-flagged intervals removed; speech there is not in the transcript"}})
    (tv.WHISPER_DIR / f"{vid}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    for vid in (a for a in sys.argv[1:] if a != "--"):  # callers pass "--" before ids
        clean(vid)


if __name__ == "__main__":
    main()
