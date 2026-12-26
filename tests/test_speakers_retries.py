#!/usr/bin/env python3
"""Readout follow-up to #7: per-channel speakers, unnamed Putin meetings, RSS retries."""
import pytest
import requests

import discover


def offchannel_category(*a):
    return discover.offchannel_category(*a)


def putin_unnamed_meeting(*a):
    return discover.putin_unnamed_meeting(*a)


def get_with_retries(*a, **k):
    return discover.get_with_retries(*a, **k)


def _ffe():
    return discover.FeedFetchError
from analyzer import detect_category


# 1. Per-channel speaker rules
@pytest.mark.parametrize("title", [
    "Михаил Мишустин встретился с главой Росавиации Дмитрием Ядровым",
    "Видеообращение Михаила Мишустина к участникам II Московского стартап-саммита",
    "Выступление Председателя Правительства на форуме «Цифровые решения»",
    "Председатель Правительства провёл совещание",
    "Встречу с Мишустиным провели в Казани",
])
def test_government_keeps_mishustin(title):
    assert offchannel_category(title, "", "government") == "mishustin_briefing"


@pytest.mark.parametrize("title", [
    "Пресс-конференция по ключевой ставке 11 сентября 2026 года",
    "Банк России сохранил ключевую ставку",
    "Решение по ключевой ставке",
    "Statement by Elvira Nabiullina, Bank of Russia Governor",
    "Эльвира Набиуллина: о денежно-кредитной политике",
    "Интервью Набиуллиной",
])
def test_cbr_keeps_nabiullina_and_key_rate(title):
    assert offchannel_category(title, "", "cbr") == "nabiullina_briefing"


@pytest.mark.parametrize("slug,title", [
    ("government", "Заседание Правительства 7 октября 2026 года"),
    ("government", "Работа Правительства. Главные события и решения недели – в дайджесте"),
    ("cbr", "Объясняем инфляцию на котах"),
    ("cbr", "Шедевры мультипликации на монете"),
])
def test_channel_noise_still_dropped(slug, title):
    assert offchannel_category(title, "", slug) == "other"


@pytest.mark.parametrize("slug", ["mfa", "un", "un_ru", "spief", ""])
def test_speaker_rules_do_not_leak_to_other_channels(slug):
    assert offchannel_category("Михаил Мишустин выступил", "", slug) == "other"
    assert offchannel_category("Пресс-конференция по ключевой ставке", "", slug) == "other"
    assert offchannel_category("Эльвира Набиуллина", "", slug) == "other"


def test_putin_lavrov_still_win_on_new_channels():
    assert offchannel_category("Владимир Путин и Михаил Мишустин", "", "government").startswith("putin_")


# 2. Unnamed Putin meetings
@pytest.mark.parametrize("title", [
    "Встреча с Председателем Правительства Михаилом Мишустиным",
    "Совещание с членами Правительства",
    "Совещание с постоянными членами Совета Безопасности",
])
def test_unnamed_putin_meeting_off_channel(title):
    assert putin_unnamed_meeting(title)
    for slug in ("government", "spief", "un_ru"):
        assert offchannel_category(title, "", slug) == "putin_briefing"


def test_unnamed_putin_meeting_from_description():
    desc = "Совещание с членами Правительства. Владимир Путин провёл совещание."
    assert offchannel_category("Об экономической ситуации", "", "spief", desc) == "putin_briefing"


@pytest.mark.parametrize("title", [
    "Михаил Мишустин встретился с генеральным директором ОСК",
    "Оперативное совещание с вице-премьерами 5 октября 2026 года",
    "Заседание Правительства 30 сентября 2026 года",
    "Совещание с членами Правления Банка России",
    "Встреча с председателем правления Сбербанка",
])
def test_unnamed_putin_meeting_no_overmatch(title):
    assert not putin_unnamed_meeting(title)


@pytest.mark.parametrize("title", ["Встреча с Председателем Правительства Михаилом Мишустиным",
                                   "Совещание с членами Правительства"])
def test_kremlin_channel_already_keeps_unnamed_meetings(title):
    assert detect_category(title, "", "kremlin").startswith("putin_")


# 3. Bounded retries
class Resp:
    def __init__(self, code, text="<feed/>"):
        self.status_code, self.text = code, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def make_get(codes):
    calls = []

    def get(url, timeout=None):
        calls.append(url)
        c = codes[len(calls) - 1]
        if isinstance(c, Exception):
            raise c
        return Resp(c)
    return get, calls


def test_retries_then_succeeds_with_backoff_and_jitter():
    get, calls = make_get([404, 500, 200])
    sleeps = []
    r = get_with_retries("u", get=get, sleep=sleeps.append, rand=lambda: 1.0, log=lambda *_: None)
    assert r.status_code == 200 and len(calls) == 3
    assert sleeps == [1.0, 2.0]
    sleeps2 = []
    get, _ = make_get([503, 200])
    get_with_retries("u", get=get, sleep=sleeps2.append, rand=lambda: 0.0, log=lambda *_: None)
    assert sleeps2 == [0.5]


def test_gives_up_after_four_attempts():
    get, calls = make_get([404] * 10)
    sleeps, logs = [], []
    with pytest.raises(_ffe()):
        get_with_retries("u", get=get, sleep=sleeps.append, rand=lambda: 1.0, log=logs.append)
    assert len(calls) == 4 and len(sleeps) == 3
    assert max(sleeps) <= discover.RSS_BACKOFF_CAP
    assert "gave up after 4" in logs[-1]


def test_connection_error_retried_and_403_not_retried():
    get, calls = make_get([requests.ConnectionError("x"), 200])
    get_with_retries("u", get=get, sleep=lambda s: None, log=lambda *_: None)
    assert len(calls) == 2
    get, calls = make_get([403, 200])
    with pytest.raises(requests.HTTPError):
        get_with_retries("u", get=get, sleep=lambda s: None, log=lambda *_: None)
    assert len(calls) == 1


def test_cap_bounds_delay():
    get, _ = make_get([500] * 20)
    sleeps = []
    with pytest.raises(_ffe()):
        get_with_retries("u", get=get, attempts=8, sleep=sleeps.append, rand=lambda: 1.0, log=lambda *_: None)
    assert sleeps == [1, 2, 4, 8, 8, 8, 8]


def test_feed_parses_description():
    xml = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
           'xmlns:media="http://search.yahoo.com/mrss/"><entry><yt:videoId>abc</yt:videoId><title>T</title>'
           '<published>2026-10-09T00:00:00+00:00</published><media:group><media:description>Совещание с членами Правительства'
           '</media:description></media:group></entry></feed>')
    get = lambda url, timeout=None: Resp(200, xml)
    out = discover.fetch_rss_entries("X", get=get, sleep=lambda s: None)
    assert out == [{"id": "abc", "title": "T", "date": "2026-10-09", "description": "Совещание с членами Правительства"}]
