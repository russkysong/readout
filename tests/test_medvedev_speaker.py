"""Medvedev is a tracked speaker: only when he is the one talking."""
import pytest

from analyzer import detect_category
from discover import _speaker_name, offchannel_category


@pytest.mark.parametrize("title,slug,expected", [
    ("Интервью Дмитрия Медведева программе «Вести в субботу»", "", "medvedev_interview"),
    ("Дмитрий Медведев - о судьбе СВО и третьей мировой", "", "medvedev_briefing"),
    ("Д.Медведев: ответы на вопросы журналистов", "", "medvedev_qa"),
    ("Dmitry Medvedev: Either a Great Power or Nothing at All", "", "medvedev_briefing"),
    ("Дмитрий Медведев выступил на съезде «Единой России»", "kremlin", "medvedev_briefing"),
])
def test_medvedev_speaking(title, slug, expected):
    assert detect_category(title, channel_slug=slug) == expected


@pytest.mark.parametrize("title,slug,expected", [
    # Someone else meets or addresses him: not his talk.
    ("Встреча с Дмитрием Медведевым", "kremlin", "putin_briefing"),
    ("Рабочая встреча с Медведевым", "", "other"),
    ("Putin's meeting with Dmitry Medvedev", "", "putin_briefing"),
    # Putin named too: Putin's event.
    ("Путин и Медведев на лыжне", "", "putin_briefing"),
    # Not him at all.
    ("Маша и Медведь: новая серия", "", "other"),
])
def test_medvedev_not_speaking(title, slug, expected):
    assert detect_category(title, channel_slug=slug) == expected


def test_offchannel_and_dedupe_know_medvedev():
    assert offchannel_category("Интервью Дмитрия Медведева ТАСС", "", "kp") == "medvedev_interview"
    assert _speaker_name("medvedev_interview") == "medvedev"
