import quote_support as qs
from verify_quotes import SourceText

RAW = ("мы в россии сожалеем что страны равийского полуострова оказались э не по своей воле втянуты "
       "в военное противостояние и это незаконно с нашей точки зрения потому что там было 15 тысяч человек")


def bad(quote, tier="auto_captions", raw=RAW):
    return bool(qs.unsupported([quote], [SourceText.from_text(tier, "x", raw)]))


def test_caption_noise_is_supported():
    q = "Мы в России сожалеем, что страны Аравийского полуострова оказались не по своей воле втянуты"
    assert not bad(q)
    assert bad(q, tier="official_text")


def test_changed_meaning_is_not():
    assert bad("страны равийского полуострова оказались по своей воле втянуты в военное противостояние")
    assert bad("и это законно с нашей точки зрения потому что там было 15 тысяч человек")
    assert bad("с нашей точки зрения потому что там было 16 тысяч человек")
    assert bad("мы в россии сожалеем что страны оказались не по своей воле втянуты")
    assert bad("очень сожалеем что страны равийского полуострова оказались не по своей воле втянуты")


def test_drop_removes_translation_renumbers_and_keeps_summaries():
    md = ('## Key Theme 1: A\n\nText.\n\n**Key Russian Quotes:**\n1. "Плохая цитата."\n   **Translation:** "Bad."\n'
          '2. "Хорошая цитата."\n   **Translation:** "Good."\n\n## Key Theme 2: B\n\nMore.\n\n'
          '**Key Russian Quotes:**\n1. "Плохая цитата."\n   **Translation:** "Bad."\n\nstray note\n\n'
          '# Анализ\n\n## Ключевая тема 1: А\n\nТекст.\n\n**Ключевые цитаты:**\n1. "Плохая цитата."\n2. "Хорошая цитата."\n')
    out = qs.drop_quotes(md, {"Плохая цитата."})
    assert "Плохая" not in out and "Bad." not in out
    assert '1. "Хорошая цитата."\n   **Translation:** "Good."' in out
    assert qs.parse_bilingual(out)["en"][2]["summary"] == "More."
    assert qs.digest_quotes(out) == {"en": ["Хорошая цитата."], "ru": ["Хорошая цитата."]}


def _gigaam(text):
    return [SourceText.from_text("gigaam_asr", "x", text)]


def test_numbers_and_units_may_be_written_two_ways():
    src = _gigaam("Погибли 170 000 человек за 2 года, ущерб составил 10 миллиардов долларов, рост 12 процентов в 21 веке.")
    good = "Погибли 170.000 человек за два года, ущерб составил 10 млрд долларов, рост 12% в XXI веке."
    assert qs.unsupported([good], src) == set()
    for wrong in (good.replace("170.000", "17.000"), good.replace("два", "три"), good.replace("млрд", "млн")):
        assert qs.unsupported([wrong], src) == {wrong}


def test_known_mishearings_apply_to_gigaam_only():
    quote = "создание промышленной зоны в экономической зоне Суэцкого канала продолжается"
    heard = "Создание промышленной зоны в экономической зоне Светского канала продолжается."
    assert qs.unsupported([quote], _gigaam(heard)) == set()
    assert qs.unsupported([quote], [SourceText.from_text("whisper_asr", "x", heard)]) == {quote}


def test_resolution_number_heard_as_two_pairs():
    raw = "как это и требуется в соответствии с резолюцией Совета Безопасности 22 54 и решениями конгресса"
    q = "как это и требуется в соответствии с резолюцией Совета Безопасности 2254"
    assert not bad(q, tier="gigaam_asr", raw=raw)
    assert bad(q.replace("2254", "2253"), tier="gigaam_asr", raw=raw)


def test_audit_recording_supports_a_quote_the_captions_got_wrong(tmp_path, monkeypatch):
    (tmp_path / "gigaam_check").mkdir()
    (tmp_path / "gigaam_check/abcdefghijk.txt").write_text("оборот вырос в девять раз за прошлый год", encoding="utf-8")
    monkeypatch.setattr(qs.tv, "GIGAAM_CHECK_DIR", tmp_path / "gigaam_check")
    monkeypatch.setattr(qs.vq, "load_sources",
                        lambda *_a: [SourceText.from_text("auto_captions", "x", "оборот вырос в де раз за прошлый год")])
    digest = tmp_path / "a.md"
    for text, wrong in (("оборот вырос в девять раз за прошлый год", 0), ("оборот вырос в восемь раз за прошлый год", 1)):
        digest.write_text(f'---\nsource: "https://www.youtube.com/watch?v=abcdefghijk"\n---\n\n'
                          f'# A\n\n## Key Theme 1: B\n\nText.\n\n**Key Russian Quotes:**\n1. "{text}"\n   **Translation:** C\n',
                          encoding="utf-8")
        assert len(qs.check_file(digest, tmp_path)[2]) == wrong


def test_quote_from_the_other_half_of_a_session_is_supported(tmp_path, monkeypatch):
    monkeypatch.setattr(qs.tv, "GIGAAM_DIR", tmp_path)
    monkeypatch.setattr(qs.tv, "GIGAAM_CHECK_DIR", tmp_path / "gigaam_check")
    monkeypatch.setattr(qs, "OTHER_PART", {"abcdefghijk": "bcdefghijkl"})
    monkeypatch.setattr(qs.vq, "load_sources", lambda *_a: [SourceText.from_text("auto_captions", "x", "первая часть встречи")])
    (tmp_path / "bcdefghijkl.txt").write_text("оборот вырос в девять раз за прошлый год", encoding="utf-8")
    digest = tmp_path / "a.md"
    for video, wrong in (("abcdefghijk", 0), ("cdefghijklm", 1)):
        digest.write_text(f'---\nsource: "https://www.youtube.com/watch?v={video}"\n---\n\n'
                          '# A\n\n## Key Theme 1: B\n\nText.\n\n**Key Russian Quotes:**\n'
                          '1. "оборот вырос в девять раз за прошлый год"\n   **Translation:** C\n', encoding="utf-8")
        assert len(qs.check_file(digest, tmp_path)[2]) == wrong
