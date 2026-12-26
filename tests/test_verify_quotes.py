"""Quotation verification: whole contiguous match only; numbers and order matter."""
import os
import tempfile
from pathlib import Path

from verify_quotes import SourceText, match_in_source, match_quote, restore_partial, widen_verified

OFFICIAL = (
    "С.В.Лавров: Группа друзей в защиту Устава ООН была создана в 2021 году. "
    "Сейчас её состав превышает 20 государств. Мы рассчитываем на дальнейший рост. "
    "Тогда было немного правил, но правила поведения были достаточно понятны."
)
CAPTIONS = "группа друзей в защиту устава оон была создана в 2021 году сейчас её состав превышает 20 государств"


def _src(text: str, tier: str = "official_text") -> SourceText:
    fd, name = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    p = Path(name)
    p.write_text(text, encoding="utf-8")
    try:
        return SourceText.load(tier, p)
    finally:
        p.unlink()


def test_contiguous_quote_verifies_despite_spacing_case_punctuation():
    m = match_in_source("Сейчас ее состав  превышает 20 государств", _src(CAPTIONS, "auto_captions"))
    assert m.status == "verified"
    assert m.occurrences == 1


def test_locator_points_at_the_quoted_span():
    src = _src(OFFICIAL)
    m = match_in_source("Сейчас её состав превышает 20 государств.", src)
    assert m.status == "verified"
    assert src.raw[m.start:m.end] == "Сейчас её состав превышает 20 государств"
    assert m.version and m.locator.endswith(f"{m.start}-{m.end}")


def test_altered_number_does_not_verify():
    m = match_in_source("Сейчас её состав превышает 30 государств.", _src(OFFICIAL))
    assert m.status != "verified"


def test_reversed_fragments_are_out_of_order():
    q = "Сейчас её состав превышает 20 государств... Группа друзей в защиту Устава ООН была создана"
    assert match_in_source(q, _src(OFFICIAL)).status == "out_of_order"


def test_in_order_but_separated_fragments_are_an_omission():
    q = "Группа друзей в защиту Устава ООН... сейчас её состав превышает 20 государств."
    m = match_in_source(q, _src(OFFICIAL))
    assert m.status == "omission"
    assert "gaps=" in m.detail


def test_middle_half_alone_is_not_verified():
    q = "Выдуманное начало фразы. Сейчас её состав превышает 20 государств. И выдуманный конец."
    m = match_in_source(q, _src(OFFICIAL))
    assert m.status in ("partial", "unsupported")
    assert m.status != "verified"


def test_added_ellipsis_on_contiguous_text_is_counted_not_hidden():
    q = "Тогда было немного правил... но правила поведения были достаточно понятны."
    m = match_in_source(q, _src(OFFICIAL))
    assert m.status == "verified"
    assert m.added_ellipses == 1


def test_sentence_boundaries_judged_on_official_text_only():
    src = _src(OFFICIAL)
    assert match_in_source("Мы рассчитываем на дальнейший рост.", src).sentence_bounded is True
    assert match_in_source("рассчитываем на дальнейший рост", src).sentence_bounded is False
    caps = _src(CAPTIONS, "auto_captions")
    assert match_in_source("сейчас её состав превышает 20 государств", caps).sentence_bounded is None


def test_unrelated_text_is_unsupported_and_no_source_is_explicit():
    assert match_in_source("Совершенно другая фраза о погоде в Париже.", _src(OFFICIAL)).status == "unsupported"
    assert match_quote("Любая цитата достаточной длины.", []).status == "no_source"


def test_official_verification_preferred_over_captions():
    m = match_quote("Сейчас её состав превышает 20 государств.",
                    [_src(OFFICIAL), _src(CAPTIONS, "auto_captions")])
    assert m.status == "verified" and m.tier == "official_text"


def test_stitched_quote_expands_to_whole_official_passage_without_speaker_label():
    from verify_quotes import expand_omission
    src = _src(OFFICIAL)
    passage, locator = expand_omission("Группа друзей… превышает 20 государств", src)
    assert passage == ("Группа друзей в защиту Устава ООН была создана в 2021 году. "
                       "Сейчас её состав превышает 20 государств.")
    assert src.raw[int(locator.rsplit(":", 1)[1].split("-")[0]):].startswith("Группа")
    assert match_in_source(passage, src).status == "verified"


def test_expansion_refuses_captions_repeated_fragments_and_long_spans():
    from verify_quotes import expand_omission
    assert expand_omission("группа друзей… превышает 20 государств", _src(CAPTIONS, "auto_captions")) is None
    repeated = _src(OFFICIAL + " Мы рассчитываем на дальнейший рост.")
    assert expand_omission("Мы рассчитываем… правила поведения", repeated) is None
    assert expand_omission("Группа друзей… достаточно понятны", _src(OFFICIAL)) is None


def test_decimal_point_cannot_disappear_in_verified_quote():
    src = _src("Объем составляет 10,5 миллиарда рублей.")
    assert match_in_source("Объем составляет 105 миллиарда рублей.", src).status != "verified"
    assert match_in_source("Объем составляет 10.5 миллиарда рублей.", src).status == "verified"


def test_source_ellipsis_is_checked_at_its_actual_position():
    src = _src("Мы готовы… к диалогу на равных условиях.")
    assert match_in_source("Мы готовы к диалогу… на равных условиях.", src).added_ellipses == 1
    assert match_in_source("Мы готовы… к диалогу на равных условиях.", src).added_ellipses == 0
    assert match_in_source("Мы готовы к диалогу…", _src("Мы готовы к диалогу…")).added_ellipses == 0


def test_complete_sentence_after_speaker_label_is_bounded():
    assert match_in_source("Группа друзей в защиту Устава ООН была создана в 2021 году.", _src(OFFICIAL)).sentence_bounded is True


def test_partial_number_cannot_match_a_longer_source_number():
    src = _src("Российский показатель составляет 2026 единиц.", "auto_captions")
    assert match_in_source("Российский показатель составляет 202", src).status != "verified"


def test_numeric_sign_and_percent_unit_cannot_be_changed():
    assert match_in_source("Показатель составляет 5 единиц.", _src("Показатель составляет −5 единиц.")).status != "verified"
    assert match_in_source("Показатель составляет 5% в год.", _src("Показатель составляет 5 в год.")).status != "verified"
    assert match_in_source("Показатель составляет 5", _src("Показатель составляет 5% в год.", "auto_captions")).status != "verified"


def test_russian_decimal_comma_and_numeric_prefix_are_not_erased():
    assert match_in_source("Объем составляет 1000 миллиарда рублей.", _src("Объем составляет 1,000 миллиарда рублей.")).status != "verified"
    for raw in ("1,5 миллиардов рублей", "-5 миллиардов рублей"):
        assert match_in_source("5 миллиардов рублей", _src(raw, "auto_captions")).status != "verified"


def test_widened_fragment_does_not_stop_at_initials_or_abbreviations():
    raw = "Вступление. Европа вбивает клинья между Россией и США, усматривая в политике при Президенте Д.Трампе «крен» в 2025 г. в пользу России. Конец."
    passage, _ = widen_verified("вбивает клинья между Россией и США, усматривая в политике при Президенте Д.Трампе", _src(raw))
    assert passage == "Европа вбивает клинья между Россией и США, усматривая в политике при Президенте Д.Трампе «крен» в 2025 г. в пользу России."


def test_widening_refuses_captions_and_repeated_fragments():
    assert widen_verified("вбивает клинья", _src("Европа вбивает клинья. Конец.", "auto_captions")) is None
    assert widen_verified("вбивает клинья", _src("Он вбивает клинья. Она вбивает клинья.")) is None


def test_partial_restores_official_wording_without_a_stray_neighbour_sentence():
    raw = ("Это очень опасная политика, которую ведут они. Но тогда нужно взять сейчас и открыть ворота Гуантанамо "
           "и оттуда всех узников Гуантанамо запустить в Сирию, пускай повоюют. Дальше другая тема.")
    quote = "Ну тогда нужно взять взять сейчас открыть ворота Гуантанама и всех оттуда узников Гуантанама запустить в Сирию Пускай повоюют."
    got = restore_partial(quote, _src(raw))
    assert got and got[0] == ("Но тогда нужно взять сейчас и открыть ворота Гуантанамо и оттуда всех узников "
                              "Гуантанамо запустить в Сирию, пускай повоюют.")


def test_partial_restore_refuses_reordered_wording():
    raw = "У Д.Трампа тоже прозвучала боязнь того, что БРИКС создаст свою валюту. Если будет так, то он обложит это объединение тарифами."
    assert restore_partial("Вот боязнь, которая тоже у Трампа прозвучала, того, что БРИКС создаст свою валюту.", _src(raw)) is None


def test_partial_restore_refuses_low_coverage_and_captions():
    raw = "Мы готовы к диалогу, но только на равноправной основе."
    assert restore_partial("Мы совсем не готовы ни к какому диалогу сейчас.", _src(raw)) is None
    assert restore_partial("Мы готовы к диалогу но только на равной основе.", _src(raw, "auto_captions")) is None
