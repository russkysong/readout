"""Off-channel floor and dedup.

MFA and Kremlin selection stay on their existing path. These checks cover
the extra-channel gate only.
"""
from pathlib import Path

from discover import (
    UN_EN_CHANNEL,
    UN_RU_CHANNEL,
    content_floor_reason,
    floor_applies,
    offchannel_category,
    resolve_channels,
    select_offchannel_items,
)

UNGA_DIGEST = {
    "path": "digests/2026-09-26/midru_Выступление_Министра_иностранных_дел_Российской_Федерации_С_2149954.md",
    "file": "midru_Выступление_Министра_иностранных_дел_Российской_Федерации_С_2149954.md",
    "title": "Выступление Министра иностранных дел Российской Федерации С.В.Лаврова",
    "title_en": "Foreign Minister Sergey Lavrov’s statement at the General Debate of the 81st Session of the UN General Assembly",
    "date": "2026-09-26",
    "category": "lavrov_briefing",
    "source": "https://mid.ru/ru/press_service/minister_speeches/",
    "duration": "",
}

RU_UNGA = {
    "id": "nKdAkawCpbQ",
    "title": "Выступление министра иностранных дел России Сергея Лаврова на сессии Генассамблеи ООН",
    "date": "2026-09-26",
    "slug": "un_ru",
    "channel_id": UN_RU_CHANNEL,
    "duration": "15:40",
    "text": "а" * 9000,
    "url": "https://www.youtube.com/watch?v=nKdAkawCpbQ",
    "category": "lavrov_briefing",
}

EN_UNGA = {
    "id": "MTtO-YXn0Co",
    "title": "Russian Federation - Foreign Minister Addresses United Nations General Debate, 81st Session",
    "date": "2026-09-26",
    "slug": "un",
    "channel_id": UN_EN_CHANNEL,
    "duration": "15:49",
    "text": "a" * 9000,
    "url": "https://www.youtube.com/watch?v=MTtO-YXn0Co",
    "category": "lavrov_briefing",
}


def test_official_ids_not_retuned_and_extra_channels_include_spief():
    channels = Path("channels.txt").read_text(encoding="utf-8")
    putin = Path("channels_putin.txt").read_text(encoding="utf-8")
    extra = Path("channels_extra.txt").read_text(encoding="utf-8")
    assert "UCrVo0BXjIUlZ-YylYF8oNxg mfa" in channels
    assert "UCZkiUDyOBtkaTWGRfGnKaHw kremlin" in putin
    live = [ln.strip() for ln in extra.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    assert live == [
        "UC5O114-PQNYkurlTg6hekZw un",
        "UCO1Sb-zzUPe4RGOT_3NIJyQ un_ru",
        "UCnVaMIzy4YxhWeUAQ2hGiyg spief",
        "UCYU2x_Ou168vbWcgH0c8t-g government",
        "UC9uayMAC_wWlEh96vCKq1Jw cbr",
        "UCSK57JMV0OJL1C7V-YOEVkQ kp",
    ]
    assert "UC2SUGBq0th33ieL6bDwOR8A" not in extra
    for slug in ("ch1", "rbc", "rossiya24", "valdai", "tass", "ria"):
        assert not any(ln.split()[:2] == ["<id>", slug] and not ln.strip().startswith("#") for ln in extra.splitlines())


def test_putin_channel_file_does_not_merge_extra():
    chans, off = resolve_channels("channels_putin.txt")
    assert off == set()
    assert chans == [("UCZkiUDyOBtkaTWGRfGnKaHw", "kremlin")]
    merged, off = resolve_channels("channels.txt")
    ids = [cid for cid, _ in merged]
    assert ids[0] == "UCrVo0BXjIUlZ-YylYF8oNxg"
    assert UN_EN_CHANNEL in ids and UN_RU_CHANNEL in ids
    assert "UCZkiUDyOBtkaTWGRfGnKaHw" not in ids
    assert off == {"un", "un_ru", "spief", "government", "cbr", "kp"}
    assert floor_applies("mfa", off) is True
    assert floor_applies("kremlin", off) is True
    assert floor_applies("un_ru", off) is True
    assert floor_applies("spief", off) is True


def test_offchannel_speaker_gate():
    assert offchannel_category(RU_UNGA["title"]).startswith("lavrov_")
    assert offchannel_category(EN_UNGA["title"]).startswith("lavrov_")
    assert offchannel_category(
        "Выступление министра иностранных дел Канады Аниты Ананд на сессии Генассамблеи ООН"
    ) == "other"
    assert offchannel_category("Москва. Кремль. Путин") == "other"
    assert offchannel_category(
        "Брифинг официального представителя МИД России М.В.Захаровой"
    ) == "other"
    assert offchannel_category(
        "Выступление заместителя министра иностранных дел России"
    ) == "other"


def test_floor_duration_transcript_or_bilateral():
    assert content_floor_reason("Интервью Лаврова", "15:00", "x") is None
    assert content_floor_reason("Интервью Лаврова", "14:59", "x" * 7999) is not None
    assert content_floor_reason("Интервью Лаврова", "1:00", "x" * 8000) is None
    assert content_floor_reason("Беседа с Президентом Сербии", "0:40", "x") is None
    assert content_floor_reason("Встреча с Премьер-министром Индии", "2:00", "") is None
    assert content_floor_reason("Сюжет", "2:10", "коротко") is not None


def test_unga_statement_not_emitted_when_midru_digest_exists():
    emit, skipped = select_offchannel_items([RU_UNGA, EN_UNGA], [UNGA_DIGEST])
    assert emit == []
    assert {row["id"] for row in skipped} == {"nKdAkawCpbQ", "MTtO-YXn0Co"}
    assert {row["skipReason"] for row in skipped} == {"existing_digest"}


def test_ru_primary_when_no_text_digest_yet():
    emit, skipped = select_offchannel_items([EN_UNGA, RU_UNGA], [])
    assert [row["id"] for row in emit] == ["nKdAkawCpbQ"]
    assert emit[0]["url"] == "https://www.youtube.com/watch?v=nKdAkawCpbQ"
    assert len(skipped) == 1
    assert skipped[0]["id"] == "MTtO-YXn0Co"
    assert skipped[0]["skipReason"] == "ru_primary_duplicate"
    assert skipped[0]["detail"] == emit[0]["url"]


def test_short_clip_skipped_and_presser_is_not_the_statement():
    short = {
        **RU_UNGA,
        "id": "shortclip",
        "duration": "2:05",
        "text": "клип",
        "url": "https://www.youtube.com/watch?v=shortclip",
    }
    presser = {
        "id": "KSQFwF8etxQ",
        "title": "Пресс-конференция С.Лаврова по итогам недели высокого уровня 81-й сессии Генеральной Ассамблеи ООН",
        "date": "2026-09-26",
        "slug": "un_ru",
        "channel_id": UN_RU_CHANNEL,
        "duration": "1:06:27",
        "text": "б" * 9000,
        "url": "https://www.youtube.com/watch?v=KSQFwF8etxQ",
        "category": "lavrov_briefing",
    }
    emit, skipped = select_offchannel_items([short, presser], [UNGA_DIGEST])
    assert [row["id"] for row in emit] == ["KSQFwF8etxQ"]
    assert skipped[0]["id"] == "shortclip"
    assert skipped[0]["skipReason"] == "floor"
