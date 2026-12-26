"""A `**Speaker:**` line after a quote names who said it (joint press conferences)."""
from digest_format import extract_quote_pairs


def test_speaker_line_attaches_to_previous_quote_only():
    region = (
        '**Key Russian Quotes:**\n'
        '1. "Мы провели переговоры."\n'
        '   **Translation:** We held talks.\n'
        '2. "Отношения стартовали ещё в XV веке."\n'
        '   **Translation:** Relations began in the 15th century.\n'
        '   **Speaker:** Н.Бурита\n'
    )
    pairs = extract_quote_pairs(region)
    assert [p["ru"] for p in pairs] == ["Мы провели переговоры.", "Отношения стартовали ещё в XV веке."]
    assert "speaker" not in pairs[0]
    assert pairs[1]["speaker"] == "Н.Бурита"
    assert pairs[1]["en"] == "Relations began in the 15th century."


def test_speaker_line_prefers_frontmatter_and_hides_unknown():
    from app import _speaker_line
    assert _speaker_line({"speakers": "С.В.Лавров, И.Дачич"}, "**Speaker:** Unknown") == "С.В.Лавров, И.Дачич"
    assert _speaker_line({}, "**Speaker:** Sergey Lavrov (Foreign Minister of Russia)\n") == "Sergey Lavrov"
    assert _speaker_line({}, "**Speaker:** Unknown") == ""
    assert _speaker_line({}, "no header") == ""
