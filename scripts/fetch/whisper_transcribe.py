#!/usr/bin/env python3
"""Proper Russian transcripts for caption-only videos, with mlx-whisper on Apple Silicon.

Writes .cache_whisper/<vid>.txt (paragraphed prose), <vid>.segments.json (timestamps and
decoder confidence) and <vid>.json (settings, audio length, screen results, untranscribed gaps,
suspect intervals). The audio stays in .cache_whisper/audio/ for checking flagged intervals.
The reading view prefers the text over captions only when the screen passed or a review
decision is recorded. Output that fails the screen goes to output/whisper_review/. Videos with
an official stenogram are skipped: the official text is better than any transcription.
Local and free; no model API is called.

  python3 scripts/fetch/whisper_transcribe.py VIDEO_ID [VIDEO_ID ...]
  python3 scripts/fetch/whisper_transcribe.py --caption-only --limit 5   # shortest first
"""
import argparse
import importlib.metadata
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import transcript_view as tv  # noqa: E402

MODEL = "mlx-community/whisper-large-v3-turbo"
AUDIO_DIR = tv.WHISPER_DIR / "audio"
PARAGRAPH_GAP_SECONDS = 1.5
PARAGRAPH_MAX_CHARS = 700
DOWNLOAD_TIMEOUT_SECONDS = 1800
REJECTED_DIR = ROOT / "output" / "whisper_rejected"  # reviewed and worse than the captions
REVIEW_DIR = ROOT / "output" / "whisper_review"  # failed the screen; not shown until reviewed
# Screening only; passing is not proof of accuracy. Low caption agreement can mean bad Whisper
# output (interpreted speech rendered as invented Russian) or bad captions (machine-translated,
# partial captions), so a failure goes to review, never straight to rejection. Agreement is
# measured in both directions: caption recall catches omissions and fragments, Whisper
# precision catches insertions.
MIN_CAPTION_RECALL = 0.6
MIN_WHISPER_PRECISION = 0.6
LENGTH_RATIO_RANGE = (0.75, 1.33)  # Whisper words / caption words
MIN_CYRILLIC_SHARE = 0.9
MAX_UNTRANSCRIBED_GAP_SECONDS = 90  # may be silence or applause, but has to be looked at
# Per-segment decoder signals that mark an interval for listening (Whisper's own fallback limits).
SUSPECT_COMPRESSION_RATIO = 2.4
SUSPECT_AVG_LOGPROB = -1.0
SUSPECT_NO_SPEECH_PROB = 0.6
# No usable captions (none on YouTube, or set aside as defective): agreement cannot be
# measured, so the transcript is screened on its own signals. Gaps and unsure segments are
# allowed up to a small share of the recording (music, applause, breaks in long broadcasts);
# each is still listed in the .json for listening.
# Low floor only: bilateral talks are half foreign speech, so the rate is not a quality signal.
NO_CAPTION_MIN_WORDS_PER_MIN = 30
NO_CAPTION_MAX_REPEATED_SHARE = 0.15  # see tv.whisper_repeated_share
NO_CAPTION_MAX_GAP_SHARE = 0.05
NO_CAPTION_MAX_SUSPECT_SHARE = 0.03


def _words(text: str) -> list[str]:
    return re.findall(r"[а-яё0-9]+", text.lower().replace("ё", "е"))


def _trigrams(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + 3]) for i in range(len(words) - 2)}


def caption_check(vid: str, text: str, audio_seconds: float = 0.0) -> dict:
    """Two-way agreement with the video's own captions, length ratio, filler and repetitions."""
    captions = tv.BACKFILL_DIR / f"{vid}.txt"
    whisper_words = _words(text)
    caption_words = _words(captions.read_text(encoding="utf-8")) if captions.exists() else []
    whisper_grams, caption_grams = _trigrams(whisper_words), _trigrams(caption_words)
    shared = len(whisper_grams & caption_grams)
    recall = shared / max(1, len(caption_grams))
    precision = shared / max(1, len(whisper_grams))
    length_ratio = len(whisper_words) / max(1, len(caption_words))
    letters = re.findall(r"[a-zа-яё]", text.lower())
    cyrillic = sum(1 for c in letters if c >= "а") / max(1, len(letters))
    _, filler, repetitions = tv.mark_whisper_filler(text)
    if not caption_words:
        wpm = len(whisper_words) / max(audio_seconds / 60, 1)
        repeated = tv.whisper_repeated_share(text)
        return {
            "check_version": tv.WHISPER_CHECK_VERSION, "mode": "no_captions",
            "words_per_minute": round(wpm), "cyrillic_share": round(cyrillic, 2),
            "repeated_share": round(repeated, 3), "filler": filler, "repetitions": repetitions,
            "passed": wpm >= NO_CAPTION_MIN_WORDS_PER_MIN and cyrillic >= MIN_CYRILLIC_SHARE
                      and repeated <= NO_CAPTION_MAX_REPEATED_SHARE,
        }
    return {
        "check_version": tv.WHISPER_CHECK_VERSION,
        "caption_recall": round(recall, 2), "whisper_precision": round(precision, 2),
        "length_ratio": round(length_ratio, 2), "cyrillic_share": round(cyrillic, 2),
        "filler": filler, "repetitions": repetitions,
        "passed": bool(caption_words) and recall >= MIN_CAPTION_RECALL
                  and precision >= MIN_WHISPER_PRECISION
                  and LENGTH_RATIO_RANGE[0] <= length_ratio <= LENGTH_RATIO_RANGE[1]
                  and cyrillic >= MIN_CYRILLIC_SHARE and not filler and not repetitions,
    }


def coverage_check(segments: list[dict], audio_seconds: float, strict: bool = True) -> dict:
    """Untranscribed stretches of the recording and segments the decoder itself was unsure of.

    strict=False (no usable captions): pass when gaps and unsure segments stay under a small
    share of the recording instead of requiring none.
    """
    gaps, cursor = [], 0.0
    for seg in segments:
        if seg["text"].strip():
            if seg["start"] - cursor > MAX_UNTRANSCRIBED_GAP_SECONDS:
                gaps.append([round(cursor), round(seg["start"])])
            cursor = max(cursor, seg["end"])
    if audio_seconds - cursor > MAX_UNTRANSCRIBED_GAP_SECONDS:
        gaps.append([round(cursor), round(audio_seconds)])
    suspect = []
    for seg in segments:
        reasons = [name for name, flagged in (
            ("compression_ratio", seg.get("compression_ratio", 0) > SUSPECT_COMPRESSION_RATIO),
            ("avg_logprob", seg.get("avg_logprob", 0) < SUSPECT_AVG_LOGPROB),
            ("no_speech_prob", seg.get("no_speech_prob", 0) > SUSPECT_NO_SPEECH_PROB and seg["text"].strip()),
            ("filler", bool(tv.mark_whisper_filler(seg["text"])[1])),
        ) if flagged]
        if reasons:
            suspect.append({"start": round(seg["start"], 1), "end": round(seg["end"], 1), "reasons": reasons})
    if strict:
        passed = not gaps and not suspect
    else:
        total = max(audio_seconds, 1)
        gap_share = sum(b - a for a, b in gaps) / total
        suspect_share = sum(s["end"] - s["start"] for s in suspect) / total
        passed = gap_share <= NO_CAPTION_MAX_GAP_SHARE and suspect_share <= NO_CAPTION_MAX_SUSPECT_SHARE
    return {"untranscribed_gaps": gaps, "suspect_intervals": suspect, "passed": passed}


def audio_duration(audio: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=noprint_wrappers=1:nokey=1", str(audio)],
                         check=True, capture_output=True, text=True)
    return float(out.stdout.strip())


def caption_only_videos(family: str = "") -> list[str]:
    """Video ids whose best Russian text is still auto-captions, shortest captions first.

    Skips corpus-tier ``skip_asr`` protocol/micro clips (see scripts/devtools/corpus_tiers.py).
    """
    import sys
    from pathlib import Path as _Path

    sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "devtools"))
    from app import _parse_fm
    import corpus_tiers as tiers  # noqa: E402

    found = {}
    for path in sorted(Path(ROOT / "digests").rglob("*.md")):
        if path.name.endswith("_core.md") or ".pre_" in path.name or "_replaced" in str(path):
            continue
        if family and not path.name.startswith(f"{family}_"):
            continue
        rel = str(path.relative_to(ROOT / "digests"))
        fm = _parse_fm(path.read_text(encoding="utf-8"))[0]
        source = fm.get("source", "")
        chosen = tv.reading_source(source, rel)
        vid = tv.youtube_id_for_digest(source, rel)
        if not (chosen and chosen[0] == "auto_captions" and vid):
            continue
        if tiers.should_skip_asr(vid, title=fm.get("title", ""), category=fm.get("category", "")):
            continue
        found[vid] = chosen[1].stat().st_size
    return sorted(found, key=found.get)


def download_audio(vid: str) -> Path:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    existing = sorted(AUDIO_DIR.glob(f"{vid}.*"))
    if existing:
        return existing[0]
    # The venv's yt-dlp: the Homebrew copy can lag behind YouTube and get HTTP 403.
    subprocess.run([sys.executable, "-m", "yt_dlp", "-f", "bestaudio", "-o", str(AUDIO_DIR / f"{vid}.%(ext)s"),
                    f"https://www.youtube.com/watch?v={vid}"],
                   check=True, capture_output=True, timeout=DOWNLOAD_TIMEOUT_SECONDS)
    return sorted(AUDIO_DIR.glob(f"{vid}.*"))[0]


def paragraphs(segments: list[dict]) -> str:
    out, current, last_end = [], [], None
    for seg in segments:
        text = seg["text"].strip()
        if not text:
            continue
        gap = last_end is not None and seg["start"] - last_end > PARAGRAPH_GAP_SECONDS
        if current and (gap or sum(len(t) for t in current) > PARAGRAPH_MAX_CHARS):
            out.append(" ".join(current))
            current = []
        current.append(text)
        last_end = seg["end"]
    if current:
        out.append(" ".join(current))
    return "\n\n".join(out) + "\n"


def transcribe(vid: str) -> None:
    import mlx_whisper
    target = tv.WHISPER_DIR / f"{vid}.txt"
    if any((d / f"{vid}.txt").exists() for d in (tv.WHISPER_DIR, REVIEW_DIR, REJECTED_DIR)):
        print(f"{vid}: already transcribed")
        return
    # Audio is kept beside the transcript so flagged intervals can be listened to and repaired.
    audio = download_audio(vid)
    audio_seconds = audio_duration(audio)
    settings = {"model": MODEL, "mlx_whisper": importlib.metadata.version("mlx-whisper"),
                "language": "ru", "condition_on_previous_text": False}
    started = time.time()
    result = mlx_whisper.transcribe(str(audio), path_or_hf_repo=MODEL, language="ru",
                                    condition_on_previous_text=settings["condition_on_previous_text"])
    elapsed = time.time() - started
    segments = [{key: seg.get(key) for key in ("start", "end", "text", "avg_logprob",
                                                "no_speech_prob", "compression_ratio")}
                for seg in result["segments"]]
    text = paragraphs(segments)
    check = caption_check(vid, text, audio_seconds)
    coverage = coverage_check(segments, audio_seconds, strict=check.get("mode") != "no_captions")
    passed = check["passed"] and coverage["passed"]
    out_dir = tv.WHISPER_DIR if passed else REVIEW_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{vid}.txt").write_text(text, encoding="utf-8")
    (out_dir / f"{vid}.segments.json").write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    (out_dir / f"{vid}.json").write_text(json.dumps({
        **settings, "audio_file": str(audio.relative_to(ROOT)), "audio_seconds": round(audio_seconds),
        "wall_seconds": round(elapsed), "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        **check, **coverage, "passed": passed}, ensure_ascii=False, indent=1), encoding="utf-8")
    verdict = "kept" if passed else "NEEDS REVIEW"
    print(f"{vid}: {audio_seconds / 60:.1f} min audio in {elapsed / 60:.1f} min "
          f"({audio_seconds / max(elapsed, 1):.1f}x real time); "
          + (f"no captions, {check['words_per_minute']} words/min, repeated {check['repeated_share']}, "
             if check.get("mode") == "no_captions" else
             f"caption recall {check['caption_recall']}, precision {check['whisper_precision']}, "
             f"length {check['length_ratio']}, ") +
          f"{len(coverage['untranscribed_gaps'])} gaps, {len(coverage['suspect_intervals'])} suspect "
          f"intervals → {verdict}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("vids", nargs="*")
    ap.add_argument("--caption-only", action="store_true")
    ap.add_argument("--family", choices=["mfa", "kremlin"], help="with --caption-only: one source family")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    vids = a.vids or (caption_only_videos(a.family or "") if a.caption_only else [])
    for vid in vids[: a.limit]:
        try:
            transcribe(vid)
        except (subprocess.SubprocessError, OSError, IndexError) as error:
            print(f"{vid}: FAILED {error}")


if __name__ == "__main__":
    main()
