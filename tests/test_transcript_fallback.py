"""Fallback transcripts in analyzer.py: captions, Whisper windows, and the completeness gate.

No network, ffmpeg or model: subprocess.run and faster_whisper are replaced by fakes.
"""
import argparse
import json
import random
import subprocess
import sys
import types
from pathlib import Path

import pytest

import analyzer as a
import transcript_view as tv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "fetch"))
import fetch_yt_transcripts as fyt  # noqa: E402
import whisper_transcribe as wt  # noqa: E402

VID = "abcdefghijk"
URL = f"https://www.youtube.com/watch?v={VID}"
_VOCAB = ("мы обсудили отношения ситуацию регионе договорились продолжить консультации уровне экспертов "
          "вопрос урегулирования должен решаться политическими средствами партнёры поддержали инициативу "
          "безопасность экономика торговля энергетика санкции переговоры делегация министр стороны").split()


def speech(seconds, words_per_segment=20):
    """Continuous 15-second segments of varied Russian, about 80 words per minute."""
    rng = random.Random(7)
    return [{"start": float(t), "end": float(min(t + 15, seconds)),
             "text": " ".join(rng.choice(_VOCAB) for _ in range(words_per_segment)) + "."}
            for t in range(0, seconds, 15)]


class FakeMedia:
    """Stands in for yt-dlp, ffprobe, ffmpeg and faster-whisper over one recording."""

    def __init__(self, seconds, segments, *, meta_seconds=None, language="ru", ffmpeg_rc=0,
                 ffmpeg_bytes=2000, vtt=None):
        self.seconds, self.segments, self.language = seconds, segments, language
        self.meta_seconds = seconds if meta_seconds is None else meta_seconds
        self.ffmpeg_rc, self.ffmpeg_bytes = ffmpeg_rc, ffmpeg_bytes
        self.vtt = vtt or {}  # (auto, lang) -> caption file text
        self.sub_langs, self.windows, self.transcribe_kwargs, self.downloads = [], [], [], 0

    def run(self, cmd, **kw):
        out = ""
        if cmd[0] == "ffprobe":
            out = json.dumps({"format": {"duration": str(self.seconds)}})
        elif cmd[0] == "ffmpeg":
            if self.ffmpeg_rc:
                if kw.get("check"):
                    raise subprocess.CalledProcessError(self.ffmpeg_rc, cmd, stderr=b"Invalid data found")
                return subprocess.CompletedProcess(cmd, self.ffmpeg_rc, b"", b"Invalid data found")
            start = cmd[cmd.index("-ss") + 1]
            self.windows.append((float(start), float(cmd[cmd.index("-t") + 1])))
            Path(cmd[-1]).write_bytes(start.encode().ljust(self.ffmpeg_bytes))
        elif "-J" in cmd:
            out = json.dumps({"id": VID, "title": "Интервью", "upload_date": "20261201",
                              "duration": self.meta_seconds})
        elif "--skip-download" in cmd:
            lang = cmd[cmd.index("--sub-langs") + 1]
            auto = "--write-auto-subs" in cmd
            self.sub_langs.append(lang)
            if (auto, lang) in self.vtt:
                template = cmd[cmd.index("-o") + 1]
                Path(template.replace("%(id)s", VID).replace("%(ext)s", f"{lang}.vtt")).write_text(
                    self.vtt[(auto, lang)], encoding="utf-8")
        else:
            self.downloads += 1
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"audio")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def transcribe(self, wav, **kw):
        self.transcribe_kwargs.append(kw)
        start = float(Path(wav).read_bytes())
        end = start + a._WINDOW_STEP + a._WINDOW_OVERLAP
        segs = [types.SimpleNamespace(start=s["start"] - start, end=s["end"] - start, text=" " + s["text"],
                                      avg_logprob=-0.2, no_speech_prob=0.01, compression_ratio=1.8)
                for s in self.segments if s["start"] >= start and s["end"] <= end]
        return iter(segs), types.SimpleNamespace(language=self.language)


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def _install(fake):
        monkeypatch.setattr(subprocess, "run", fake.run)
        monkeypatch.setitem(sys.modules, "faster_whisper",
                            types.SimpleNamespace(WhisperModel=lambda *args, **kw: fake))
        return fake
    return _install


def vtt(text_lines):
    cues = "\n\n".join(f"00:00:{i % 60:02d}.000 --> 00:00:{i % 60:02d}.900\n{line}"
                       for i, line in enumerate(text_lines))
    return f"WEBVTT\nKind: captions\nLanguage: ru\n\n{cues}\n"


# --- captions -------------------------------------------------------------------------------

def test_strip_vtt_drops_header_but_not_speech():
    raw = ("\ufeffWEBVTT\nKind: captions\nLanguage: ru\n\n1\n00:00:00.000 --> 00:00:01.000\n"
           "<c>Добрый</c> день\n\n2\n00:00:01.000 --> 00:00:02.000\nДобрый день\n\n"
           "3\n00:00:02.000 --> 00:00:03.000\nLanguage: как это по-русски\n")
    assert a._strip_vtt(raw) == "Добрый день\nLanguage: как это по-русски"
    # no blank line between the header and the first cue
    assert a._strip_vtt("WEBVTT\nKind: captions\n00:00.000 --> 00:01.000\nДа") == "Да"


@pytest.mark.parametrize("auto,tier", [(False, "uploaded_captions"), (True, "auto_captions")])
def test_captions_are_labelled_unverified(install, auto, tier):
    fake = install(FakeMedia(600, [], vtt={(auto, "ru"): vtt([s["text"] for s in speech(300)])}))
    data = a.get_transcript_text_from_youtube(URL)
    assert data["source_tier"] == tier
    assert data["transcript_status"] == "unverified_captions"
    assert "Kind:" not in data["text"] and "Language:" not in data["text"]
    assert fake.downloads == 0
    front = a._build_frontmatter(data={**data, "title_en": "Interview"}, args=argparse.Namespace())
    assert 'transcript_status: "unverified_captions"' in front


def test_english_captions_never_used(install):
    english = vtt([f"This is English sentence number {i} of the interview." for i in range(40)])
    fake = install(FakeMedia(600, speech(600), vtt={(False, "en"): english, (True, "en"): english}))
    data = a.get_transcript_text_from_youtube(URL)
    assert set(fake.sub_langs) == {"ru-orig", "ru"}
    assert data["source_tier"] == "whisper_asr" and "transcript_status" not in data
    assert "English" not in data["text"]


def test_fetched_captions_keep_their_label_and_stay_below_official(install, tmp_path, monkeypatch):
    install(FakeMedia(600, [], vtt={(False, "ru"): vtt([s["text"] for s in speech(300)])}))
    monkeypatch.setattr(fyt, "BACKFILL", tmp_path / "backfill")
    monkeypatch.setattr(tv, "BACKFILL_DIR", tmp_path / "backfill")
    monkeypatch.setattr(tv, "WHISPER_DIR", tmp_path / "whisper")
    fyt.main([VID])
    assert json.loads((tmp_path / "backfill" / f"{VID}.source.json").read_text()) == {
        "source_tier": "uploaded_captions", "transcript_status": "unverified_captions"}
    assert [tier for tier, _ in tv.source_candidates(URL)] == ["uploaded_captions"]
    (tmp_path / "backfill" / f"{VID}.official.ru.txt").write_text("Стенограмма", encoding="utf-8")
    assert [tier for tier, _ in tv.source_candidates(URL)] == ["official_text", "uploaded_captions"]


# --- Whisper: windows, timestamps, language -------------------------------------------------

def test_overlapping_windows_lose_and_repeat_nothing(install):
    reference = speech(3000)
    fake = install(FakeMedia(3000, reference))
    text = a._whisper_transcribe(URL, VID, expected_seconds=3000)
    assert [start for start, _ in fake.windows] == [0, 1200, 2400]
    assert all(length == 1260 for _, length in fake.windows)
    assert text.split() == " ".join(s["text"] for s in reference).split()
    stored = json.loads(Path(f".cache_whisper/{VID}.segments.json").read_text(encoding="utf-8"))
    assert [(s["start"], s["end"]) for s in stored] == [(s["start"], s["end"]) for s in reference]
    meta = json.loads(Path(f".cache_whisper/{VID}.json").read_text(encoding="utf-8"))
    assert meta["passed"] and meta["untranscribed_gaps"] == [] and meta["audio_seconds"] == 3000


def test_segment_crossing_the_join_loses_only_repeated_words():
    merged = [{"start": 1190.0, "end": 1210.0, "text": "Мы готовы"},
              {"start": 1210.0, "end": 1228.0, "text": "к честному диалогу, на равной"}]
    a._merge_window(merged, [{"start": 1215.0, "end": 1240.0, "text": "диалогу на равной основе."},
                             {"start": 1240.0, "end": 1250.0, "text": "Спасибо."}], 1200, 1260)
    assert " ".join(s["text"] for s in merged) == "Мы готовы к честному диалогу, на равной основе. Спасибо."
    # decodes that disagree: kept twice rather than lost
    assert a._drop_repeated_prefix("на равной", "совсем другие слова") == "совсем другие слова"


def test_tail_kept_when_next_window_is_silent_there():
    merged = [{"start": 1235.0, "end": 1260.0, "text": "Последние слова."}]
    a._merge_window(merged, [], 1200, 1260)
    a._merge_window(merged, [{"start": 1300.0, "end": 1310.0, "text": "Дальше."}], 1200, 1260)
    assert [s["text"] for s in merged] == ["Последние слова.", "Дальше."]


def test_language_is_detected_not_forced(install):
    fake = install(FakeMedia(600, speech(600)))
    a._whisper_transcribe(URL, VID)
    assert fake.transcribe_kwargs[0]["language"] is None and fake.transcribe_kwargs[0]["multilingual"]


def test_cyrillic_limit_depends_on_detected_languages():
    mixed = " ".join(s["text"] for s in speech(600)) + " " + "translated question from the host " * 60
    share = a._screen_whisper(mixed, None, 600, ["ru"])["cyrillic_share"]
    assert a._MIN_CYRILLIC_SHARE_MIXED < share < a._MIN_CYRILLIC_SHARE
    assert any("Cyrillic" in f for f in a._screen_whisper(mixed, None, 600, ["ru"])["failures"])
    assert not any("Cyrillic" in f for f in a._screen_whisper(mixed, None, 600, ["en", "ru"])["failures"])


# --- Whisper: failures are never cached as transcripts --------------------------------------

def assert_not_cached():
    assert not Path(f".cache_whisper/{VID}.txt").exists()


def test_ffmpeg_failure_is_raised(install):
    install(FakeMedia(600, speech(600), ffmpeg_rc=183))
    with pytest.raises(RuntimeError, match=r"ffmpeg failed \(rc=183\).*Invalid data found"):
        a._whisper_transcribe(URL, VID)
    assert_not_cached()


def test_ffmpeg_empty_output_is_raised(install):
    install(FakeMedia(600, speech(600), ffmpeg_bytes=78))
    with pytest.raises(RuntimeError, match="wrote no audio"):
        a._whisper_transcribe(URL, VID)
    assert_not_cached()


def test_incomplete_download_is_raised_before_decoding(install):
    fake = install(FakeMedia(600, speech(600), meta_seconds=3600))
    with pytest.raises(RuntimeError, match="incomplete: 600s of 3600s"):
        a.get_transcript_text_from_youtube(URL)
    assert fake.windows == []
    assert_not_cached()


@pytest.mark.parametrize("segments,reason", [
    (speech(300), "untranscribed"),                                    # stops after 5 of 60 minutes
    (speech(3600, words_per_segment=3), "implausibly short"),          # 12 words/min
    ([{**s, "text": "Это единственный международный механизм содействия урегулированию."}
      for s in speech(3600)], "decoder loop"),
])
def test_bad_output_goes_to_review_not_cache(install, segments, reason):
    assert len(" ".join(s["text"] for s in segments)) > 300  # the old completeness test
    fake = install(FakeMedia(3600, segments))
    with pytest.raises(RuntimeError, match=reason):
        a._whisper_transcribe(URL, VID, expected_seconds=3600)
    assert_not_cached()
    held = json.loads(Path(f"output/whisper_review/{VID}.json").read_text(encoding="utf-8"))
    assert held["passed"] is False and held["failures"]
    # not decoded again, and still not returned as a transcript
    with pytest.raises(RuntimeError, match="failed the screen earlier"):
        a._whisper_transcribe(URL, VID, expected_seconds=3600)
    assert fake.downloads == 1


def test_midru_video_uses_the_same_gate(install):
    install(FakeMedia(3600, speech(300)))
    with pytest.raises(RuntimeError, match="untranscribed"):
        a._midru_video_transcribe("https://mid.ru/v.mp4", cache_key="https://mid.ru/1")
    assert list(Path(".").glob(".cache_whisper/*.txt")) == []


def test_old_cache_is_screened_on_read(install):
    fake = install(FakeMedia(3600, speech(3600)))
    cache = Path(".cache_whisper")
    cache.mkdir()
    truncated = " ".join(s["text"] for s in speech(120))
    assert len(truncated) > 300
    (cache / f"{VID}.txt").write_text(truncated, encoding="utf-8")
    assert len(a._whisper_transcribe(URL, VID, expected_seconds=3600)) > 10 * len(truncated)
    assert fake.downloads == 1
    a._whisper_transcribe(URL, VID, expected_seconds=3600)  # the new text is a valid cache hit
    assert fake.downloads == 1


def test_failed_sidecar_blocks_cache_unless_reviewed(tmp_path):
    cache = tmp_path / f"{VID}.txt"
    cache.write_text("Текст", encoding="utf-8")
    sidecar = tmp_path / f"{VID}.json"
    sidecar.write_text(json.dumps({"passed": False}), encoding="utf-8")
    assert a._cached_whisper_text(cache, 0) is None
    sidecar.write_text(json.dumps({"passed": False, "review": {"decision": "shown_pending_audio_check"}}),
                       encoding="utf-8")
    assert a._cached_whisper_text(cache, 0) == "Текст"


def test_limits_match_whisper_transcribe():
    assert (a._MIN_CYRILLIC_SHARE, a._MIN_WORDS_PER_MIN, a._MAX_REPEATED_SHARE, a._MAX_GAP_SECONDS,
            a._MAX_GAP_SHARE, a._MAX_SUSPECT_SHARE, a._SUSPECT_COMPRESSION_RATIO, a._SUSPECT_AVG_LOGPROB,
            a._SUSPECT_NO_SPEECH_PROB) == (
        wt.MIN_CYRILLIC_SHARE, wt.NO_CAPTION_MIN_WORDS_PER_MIN, wt.NO_CAPTION_MAX_REPEATED_SHARE,
        wt.MAX_UNTRANSCRIBED_GAP_SECONDS, wt.NO_CAPTION_MAX_GAP_SHARE, wt.NO_CAPTION_MAX_SUSPECT_SHARE,
        wt.SUSPECT_COMPRESSION_RATIO, wt.SUSPECT_AVG_LOGPROB, wt.SUSPECT_NO_SPEECH_PROB)
