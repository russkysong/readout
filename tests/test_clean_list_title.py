#!/usr/bin/env python3
"""List titles drop leading YouTube emoji and hashtags; the rest stays as written."""
from app import _clean_list_title


def test_strips_leading_emoji_and_hashtag():
    raw = "🔴#ПрямойЭфир: Совместная пресс-конференция…"
    assert _clean_list_title(raw) == "Совместная пресс-конференция…"


def test_keeps_hashtag_after_the_start():
    assert _clean_list_title("Talks on #BRICS today") == "Talks on #BRICS today"


def test_keeps_title_that_is_only_a_hashtag():
    assert _clean_list_title("#Kremlin") == "#Kremlin"


def test_strips_emoji_with_variation_selector_and_zwj():
    assert _clean_list_title("⚡️ 👨‍💼 | Интервью Лаврова") == "Интервью Лаврова"


def test_strips_several_hashtags_and_separators():
    assert _clean_list_title("#Лавров #МИД_России — Брифинг") == "Брифинг"


def test_empty_title_stays_empty():
    assert _clean_list_title("") == ""


from app import _list_title_ru  # noqa: E402


def test_list_title_drops_lavrov_office_and_name():
    t = "Интервью Министра иностранных дел Российской Федерации С.В.Лаврова для проекта «Наше Крещение», Москва"
    assert _list_title_ru(t, "lavrov") == "Интервью для проекта «Наше Крещение», Москва"


def test_list_title_drops_short_name_and_zakharova_office():
    assert _list_title_ru("Ответы С.Лаврова на вопросы СМИ", "lavrov") == "Ответы на вопросы СМИ"
    t = "Брифинг официального представителя МИД России М.В.Захаровой, Москва, 20 ноября 2026 года"
    assert _list_title_ru(t, "zakharova") == "Брифинг, Москва, 20 ноября 2026 года"


def test_list_title_keeps_joint_titles_other_speakers_and_one_word():
    joint = "Совместная пресс-конференция С.Лаврова и Министра иностранных дел Египта"
    assert _list_title_ru(joint, "lavrov") == joint
    assert _list_title_ru("Ответы С.Лаврова на вопросы", "putin") == "Ответы С.Лаврова на вопросы"
    assert _list_title_ru("Интервью С.Лаврова", "lavrov") == "Интервью С.Лаврова"
    assert _list_title_ru("С.Лавров принял участие в заседании", "lavrov") == "С.Лавров принял участие в заседании"
