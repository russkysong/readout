"""Zakharova is not digested (MFA channels already summarise her); WAF pages retried; short talks kept."""
from discover import MIDRU_DESKTOP_URLS, MIDRU_TRANSCRIPT_URLS, detect_category, is_waf_block, skipped_category


def test_zakharova_is_skipped():
    for title in ("Брифинг М.Захаровой, Москва, 20 ноября 2026 года",
                  "Russian MFA Spokeswoman Maria Zakharova briefing, Moscow, November 20, 2026"):
        cat = detect_category(title, "https://www.youtube.com/watch?v=x", "mfa")
        assert cat == "zakharova_briefing"
        assert skipped_category(cat)
    assert not any("spokesman" in u for u in MIDRU_TRANSCRIPT_URLS + MIDRU_DESKTOP_URLS)


def test_lavrov_videos_still_digested():
    cat = detect_category("Интервью С.Лаврова для проекта «Наше Крещение. Предстоятель», Москва, 20 ноября 2026 года",
                          "https://www.youtube.com/watch?v=x", "mfa")
    assert cat.startswith("lavrov")
    assert not skipped_category(cat)


def test_waf_block_page_detected():
    assert is_waf_block("Request Rejected", "")
    assert is_waf_block("", "The requested URL was rejected. Your support ID is: 123")
    assert not is_waf_block("Брифинг официального представителя МИД России М.В.Захаровой", "Короткий текст")


def test_short_talks_kept_on_every_channel():
    from discover import content_floor_reason
    for title in ("С.Лавров и А.Вулин, Москва, 11 ноября 2026 года",
                  "С.Лавров и С.Коммасит «на полях» 21-го Восточноазиатского саммита",
                  "Переговоры С.Лаврова с Министром иностранных дел Индии",
                  "Беседа с Дональдом Трампом", "Встреча с Эмомали Рахмоном"):
        assert content_floor_reason(title, "1:00", "x" * 500) is None, title


def test_short_non_talks_cut():
    from discover import content_floor_reason
    for title in ("Ответы С.Лаврова на вопросы СМИ, Шэньчжэнь, 18 ноября 2026 года",
                  "Выступление С.Лаврова в ходе 21-го Восточноазиатского саммита",
                  "Интервью С.Лаврова по случаю 80-летия Святейшего Патриарха",
                  "С.Лавров прибыл на Филиппины, Манила, 17 ноября 2026 года"):
        assert content_floor_reason(title, "5:00", "x" * 3000) is not None, title
