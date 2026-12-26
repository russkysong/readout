"""Whisper screen for videos without usable captions."""
import random
import sys
from pathlib import Path

import transcript_view as tv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "fetch"))
import whisper_transcribe as wt  # noqa: E402

_VOCAB = ("мы обсудили отношения ситуацию регионе договорились продолжить консультации уровне экспертов "
          "вопрос урегулирования должен решаться политическими средствами партнёры поддержали инициативу "
          "безопасность экономика торговля энергетика санкции переговоры делегация министр стороны позиция "
          "сотрудничество развитие интересы граждан проекты инвестиции транспорт границы договор").split()
_rng = random.Random(7)
SPEECH = " ".join(" ".join(_rng.choice(_VOCAB) for _ in range(12)) + "." for _ in range(80))
LOOP = SPEECH[:200] + " " + "Это единственный международный механизм содействия урегулированию. " * 40


def test_filler_and_loops_found():
    _, filler, reps = tv.mark_whisper_filler("Продолжение следует... " + LOOP)
    assert filler == ["продолжение следует"]
    assert reps and reps[0].startswith("Это единственный")
    # short repeats over applause are speech, not a loop
    assert tv.mark_whisper_filler("Спасибо. Спасибо. Спасибо. Спасибо. Спасибо.")[2] == []


def test_repeated_share_separates_loops():
    assert tv.whisper_repeated_share(SPEECH) < 0.05
    assert tv.whisper_repeated_share(LOOP) > wt.NO_CAPTION_MAX_REPEATED_SHARE


def test_no_caption_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "BACKFILL_DIR", tmp_path)  # no captions file for this id
    ok = wt.caption_check("nocaptions01", SPEECH, audio_seconds=600)
    assert ok["mode"] == "no_captions" and ok["passed"]
    bad = wt.caption_check("nocaptions01", LOOP, audio_seconds=300)
    assert not bad["passed"]


def test_lenient_coverage_allows_small_gaps():
    segs = [{"start": 0, "end": 1000, "text": "речь"}, {"start": 1100, "end": 3600, "text": "речь"}]
    assert not wt.coverage_check(segs, 3600, strict=True)["passed"]
    assert wt.coverage_check(segs, 3600, strict=False)["passed"]
