#!/usr/bin/env python3
"""Fetch + clean a Kremlin YouTube transcript and print a ready-to-digest block.

Usage:  python scripts/devtools/backfill_fetch.py <video_id>
Prints: header (URL/Title/Date/Speakers) + clean Russian transcript on stdout.
Uses YouTube auto-captions (ASR) — fast, no Whisper. Captions are good enough
for thematic digests; re-run a single video through analyzer.py --youtube for
quote-level precision if ever needed.
"""
import re, subprocess, sys, json, os

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "backfill_transcripts")  # repo root cache
os.makedirs(CACHE, exist_ok=True)


def _yt(args):
    return subprocess.run(["yt-dlp", "--no-warnings", *args],
                          capture_output=True, text=True, timeout=180)


def fetch_clean(vid: str) -> str:
    txt = os.path.join(CACHE, f"{vid}.txt")
    if os.path.exists(txt):
        return open(txt, encoding="utf-8").read()
    vtt = os.path.join(CACHE, f"{vid}.ru.vtt")
    if not os.path.exists(vtt):
        import time
        for attempt in range(4):
            r = _yt(["--sleep-requests", "2", "--retries", "5",
                     "--skip-download", "--write-auto-sub", "--sub-lang", "ru",
                     "--sub-format", "vtt", "-o", os.path.join(CACHE, "%(id)s.%(ext)s"),
                     f"https://www.youtube.com/watch?v={vid}"])
            if os.path.exists(vtt):
                break
            # rate limit or passing error: back off, don't mislabel as "no captions"
            combined = ((r.stderr or "") + (r.stdout or "")).lower()
            if "no subtitles" in combined:
                break
            time.sleep(20 * (attempt + 1))
    if not os.path.exists(vtt):
        raise SystemExit(f"no Russian captions for {vid} — needs Whisper "
                         f"(run: python3 analyzer.py --youtube "
                         f"https://www.youtube.com/watch?v={vid} "
                         f"--max-transcript-chars 1000000)")
    lines, prev = [], ""
    for ln in open(vtt, encoding="utf-8").read().splitlines():
        if "-->" in ln or not ln.strip() or ln.startswith(("WEBVTT", "Kind:", "Language:")):
            continue
        ln = re.sub(r"<[^>]+>", "", ln)
        ln = re.sub(r"&nbsp;|&lrm;", " ", ln).strip()
        if ln and ln != prev:
            lines.append(ln); prev = ln
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    open(txt, "w", encoding="utf-8").write(text)
    return text


def meta(vid: str) -> dict:
    r = _yt(["--print", "%(title)s|%(upload_date)s", f"https://www.youtube.com/watch?v={vid}"])
    title, date = "", ""
    if r.returncode == 0 and "|" in r.stdout:
        # rsplit on the LAST "|": some titles carry their own "|" separator
        # (bilingual "Русский | English"), which would otherwise steal the split.
        title, date = r.stdout.strip().rsplit("|", 1)
        if len(date) == 8:
            date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return {"title": title, "date": date}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("vid")
    ap.add_argument("--part", type=int, default=0, help="which slice to print (1..of)")
    ap.add_argument("--of", type=int, default=0, help="total slices to split the transcript into")
    a = ap.parse_args()
    text = fetch_clean(a.vid)
    m = meta(a.vid)
    total = len(text)
    note = ""
    if a.of and a.part:
        size = -(-total // a.of)  # ceil
        text = text[(a.part - 1) * size: a.part * size]
        note = f" part {a.part}/{a.of}"
    print(f"URL: https://www.youtube.com/watch?v={a.vid}")
    print(f"Title: {m['title'] or '(fill in)'}")
    print(f"Date: {m['date'] or '(fill in — use original broadcast date)'}")
    print("Speakers: Владимир Путин (если не указано иное в заголовке)")
    print()
    print(f"[transcript{note} — {len(text):,} of {total:,} chars, YouTube ASR]")
    print(text)
