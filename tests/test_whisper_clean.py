import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "fetch"))

import whisper_clean as wc  # noqa: E402


def seg(start, end, text, logprob=-0.2, comp=1.2):
    return {"start": start, "end": end, "text": text, "avg_logprob": logprob,
            "no_speech_prob": 0.01, "compression_ratio": comp}


SEGS = [
    seg(0, 5, "Мы провели полезные переговоры."),
    seg(5, 20, "Субтитры создавал DimaTorzok", comp=3.0),
    seg(20, 25, "Мы договорились о дальнейших шагах."),
]


def test_flagged_segments_are_dropped_and_marked():
    kept, dropped = wc.split_segments(SEGS)
    assert [s["text"] for s in kept] == ["Мы провели полезные переговоры.", "Мы договорились о дальнейших шагах."]
    assert len(dropped) == 1
    text = wc.build_text(kept, dropped)
    assert wc.CUT_MARKER in text
    assert "DimaTorzok" not in text


def test_no_marker_when_nothing_was_cut():
    kept, dropped = wc.split_segments([SEGS[0], seg(5, 9, "Следующая фраза.")])
    assert dropped == []
    assert wc.CUT_MARKER not in wc.build_text(kept, dropped)


def test_kept_share_is_time_based():
    kept, _ = wc.split_segments(SEGS)
    assert round(wc.kept_share(kept, 25), 2) == 0.4
