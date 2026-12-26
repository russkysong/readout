#!/usr/bin/env python3
"""Speaker names, dashboard labels and Telegram retries."""
import re
from pathlib import Path

import pytest
import requests

import discover

ROOT = Path(__file__).resolve().parents[1]
oc = discover.offchannel_category

PROBES = [
    # NEG: must stay dropped
    ("government", "Оперативное совещание с вице-премьерами 12 октября 2026 года", "other"),
    ("cbr", "Совещание с членами Правления Банка России", "other"),
    ("government", "Встреча с председателем правления Сбербанка", "other"),
    ("spief", "Встреча с председателем правления Сбербанка", "other"),
    ("cbr", "Встреча с председателем правления Сбербанка Германом Грефом", "other"),
    # FP: passing mentions / foreign governments / explainers
    ("government", "Вице-премьер рассказал о поручениях Михаила Мишустина", "other"),
    ("government", "Заседание Правительства: Мишустин не выступал, доклад Решетникова", "other"),
    ("government", "Председатель Правительства Белоруссии посетил Москву", "other"),
    ("cbr", "Как банки реагируют на ключевую ставку? Объясняем на котах", "other"),
    ("spief", "Совещание с членами Правительства Республики Татарстан", "other"),
    ("un_ru", "Встреча с председателем правительства Индии", "other"),
    # Kept on purpose: Mishustin takes part in the meeting; third-party interview is her speaking.
    ("government", "Встречу с Мишустиным провели в Казани", "mishustin_briefing"),
    ("cbr", "Интервью Набиуллиной телеканалу РБК", "nabiullina_briefing"),
    # FN: must now be caught
    ("government", "Путин провёл совещание с членами Правительства", "putin_briefing"),
    ("spief", "Совещание с членами правительства", "putin_briefing"),
    ("government", "Встреча Президента с Председателем Правительства", "putin_briefing"),
    ("government", "Глава Правительства провёл стратсессию", "mishustin_briefing"),
    ("government", "Премьер-министр РФ выступил в Госдуме с отчётом", "mishustin_briefing"),
    ("government", "Отчёт Правительства в Государственной Думе", "mishustin_briefing"),
    ("cbr", "Эльвира Набиуллина выступила в Госдуме", "nabiullina_briefing"),
    ("cbr", "Председатель Банка России выступила в Совете Федерации", "nabiullina_briefing"),
    ("cbr", "Решение Совета директоров: ставка снижена до 15%", "nabiullina_briefing"),
    ("cbr", "Глава ЦБ на ПМЭФ", "nabiullina_briefing"),
    ("spief", "Совещание с членами Совбеза", "putin_briefing"),
    # Policy document publication, not a speech: stays dropped (as in the saved-feed replay).
    ("cbr", "Основные направления единой государственной денежно-кредитной политики на 2027-2029 годы", "other"),
]


@pytest.mark.parametrize("slug,title,want", PROBES, ids=[f"{s}:{t[:40]}" for s, t, _ in PROBES])
def test_speaker_names(slug, title, want):
    got = oc(title, "", slug)
    assert got == want or (want == "putin_briefing" and got.startswith("putin_")), got


def test_description_only_putin():
    desc = "Совещание с членами Правительства. Владимир Путин провёл совещание."
    assert oc("Об экономической ситуации", "", "government", desc) == "putin_briefing"


@pytest.mark.parametrize("title", [
    "Премьер-министр Индии прибыл в Москву",
    "Глава Правительства Казахстана выступил",
    "Председатель Правительства Белоруссии посетил Москву",
])
def test_foreign_premiers_not_mishustin(title):
    assert oc(title, "", "government") == "other"


def test_bare_premier_title_needs_russian_qualifier():
    assert oc("Премьер-министр выступил", "", "government") == "other"


# Dashboard labels
def test_speaker_label_js_knows_new_speakers():
    html = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    fn = re.search(r"function speakerLabel\(spk0\) \{(.*?)\n\}", html, re.S).group(1)
    assert "startsWith('mishustin')) return 'Mishustin'" in fn
    assert "startsWith('nabiullina')) return 'Nabiullina'" in fn
    assert "startsWith('medvedev')) return 'Medvedev'" in fn
    for key in ("mishustin", "nabiullina", "medvedev"):
        assert f'data-spk="{key}"' in html


def test_app_labels_and_by_voice_include_new_speakers():
    import app
    labels = dict(app.SPEAKER_LABELS)
    assert labels["mishustin"] == "Mishustin" and labels["nabiullina"] == "Nabiullina"
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    by_voice = src[src.index("# By voice"):src.index("speakers = []", src.index("# By voice"))]
    assert '("mishustin", "Mishustin")' in by_voice and '("nabiullina", "Nabiullina")' in by_voice
    assert '("medvedev", "Medvedev")' in by_voice


# Telegram fetch goes through the bounded retry helper.
class Resp:
    def __init__(self, code, text=""):
        self.status_code, self.text = code, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_telegram_fetch_retries_and_keeps_headers():
    calls = []
    html = '<a href="https://mid.ru/ru/foreign_policy/news/2050123/">x</a>'
    seq = [requests.ConnectionError("x"), Resp(503), Resp(200, html)]

    def get(url, headers=None, timeout=None):
        calls.append(headers)
        r = seq[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r

    sleeps = []
    out = discover.fetch_telegram_mid_article_urls(get=get, sleep=sleeps.append)
    assert len(calls) == 3 and len(sleeps) == 2
    assert all(h and "User-Agent" in h for h in calls)
    assert any("2050123" in u for u in out)


def test_telegram_fetch_gives_up_quietly():
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        return Resp(500)

    assert discover.fetch_telegram_mid_article_urls(get=get, sleep=lambda s: None) == []
    assert len(calls) == discover.RSS_ATTEMPTS
