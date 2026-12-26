"""kremlin.ru stenogram parsing must keep every spoken sentence and nothing else."""

from scripts.fetch.fetch_kremlin_via_wayback import parse_article
from scripts.fetch.fetch_official_transcripts import normalize_stenogram

PAGE = """<html><body><article>
<p>6 сентября 2012 года</p>
<div class="read__cut masha-ignore"><h3>Смотрите также</h3><a>Сайт председательства России</a></div>
<p><b>К.Оуэн:</b> Здравствуйте! И первый мой вопрос касается саммита
<a>АТЭС</a><span class="read__tooltip masha-ignore">Краткая справка Азиатско-тихоокеанское сотрудничество</span>.</p>
<p><b>В.Путин:</b> Это правда. Мы сосредоточимся на экономике.</p>
<blockquote><p>Мы сосредоточимся на экономике.</p></blockquote>
<p><b>К.Оуэн:</b> Спасибо.</p>
<p><b>В.Путин:</b> Эрдоган мне предлагал, спросите у вашего Президента. Так и было. Я говорю: я должен подумать.</p>
<p><b>К.Оуэн:</b> Последний вопрос.</p>
<p><b>В.Путин:</b> Спасибо Вам.</p>
</article></body></html>"""


def test_kremlin_page_keeps_opening_question_and_drops_page_furniture():
    text = normalize_stenogram(parse_article(PAGE))
    assert text.startswith("К.Оуэн: Здравствуйте! И первый мой вопрос касается саммита АТЭС.")
    assert "Краткая справка" not in text
    assert "Смотрите также" not in text
    assert text.count("Мы сосредоточимся на экономике.") == 1


def test_reported_speech_with_colon_is_not_a_speaker_label():
    text = normalize_stenogram(parse_article(PAGE))
    assert (
        "В.Путин: Эрдоган мне предлагал, спросите у вашего Президента. "
        "Так и было. Я говорю: я должен подумать."
    ) in text


def test_word_before_colon_mid_sentence_is_not_a_speaker_label():
    page = PAGE.replace("Мы сосредоточимся на экономике.</p>", "Мы сосредоточимся на экономике.</p><p>Вопрос: вот сейчас, в ходе Конгресса?</p>", 1)
    text = normalize_stenogram(parse_article(page))
    assert "Мы сосредоточимся на экономике. Вопрос: вот сейчас, в ходе Конгресса?" in text


def test_long_english_job_title_keeps_trailing_name():
    page = PAGE.replace("<b>К.Оуэн:</b> Здравствуйте!", "<b>Anchor of The Russia Today Tv Channel KEVIN OWEN:</b> Hello!")
    assert normalize_stenogram(parse_article(page)).startswith("KEVIN OWEN: Hello!")


def test_interpreted_speaker_keeps_name_across_split_tags():
    # kremlin.ru marks interpreted speech as <b>Name </b><i>(как переведено)</i><b>: </b>.
    page = PAGE.replace(
        "<p><b>К.Оуэн:</b> Спасибо.</p>",
        "<p><b>Х.Ван Ромпёй </b><i>(как переведено)</i><b>: </b>Спасибо, господин Президент!</p>",
        1,
    )
    text = normalize_stenogram(parse_article(page))
    assert "Х.Ван Ромпёй (как переведено): Спасибо, господин Президент!" in text
    assert "экономике. Х.Ван Ромпёй" not in text


def test_interpreted_question_stays_in_the_body():
    page = PAGE.replace(
        "<p><b>К.Оуэн:</b> Последний вопрос.</p>",
        "<p><b>Вопрос </b><i>(как переведено)</i><b>: </b>Последний вопрос.</p>",
        1,
    )
    text = normalize_stenogram(parse_article(page))
    assert "Последний вопрос." in text
    assert not any(t.startswith("Вопрос (как переведено):") for t in text.split("\n\n"))
