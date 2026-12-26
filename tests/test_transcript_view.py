#!/usr/bin/env python3
"""Separate /t/<id> transcript view from backfill_transcripts."""
from pathlib import Path

from app import app, digest_public_id
from transcript_view import parse_transcript_text, load_transcript, youtube_id_for_digest

TUCKER_REL = "2024-02-09/kremlin_ncPW2pyOzJU.md"
TUCKER_SRC = "https://www.youtube.com/watch?v=ncPW2pyOzJU"


def test_youtube_id_from_source_and_rel():
    assert youtube_id_for_digest(TUCKER_SRC, TUCKER_REL) == "ncPW2pyOzJU"
    assert youtube_id_for_digest("", TUCKER_REL) == "ncPW2pyOzJU"


def test_mid_article_id_from_source():
    from transcript_view import mid_article_id_for_digest

    assert (
        mid_article_id_for_digest(
            "https://mid.ru/ru/press_service/minister_speeches/2077070/", ""
        )
        == "2077070"
    )
    assert mid_article_id_for_digest("https://www.youtube.com/watch?v=abc", "") is None


def test_parse_prose_unlabeled():
    raw = (
        "Уважаемый Владимир Владимирович, добрый день. "
        "Мы проводим форум в режиме видеоконференции. "
        "А теперь с удовольствием предоставляю вам слово. "
        "Прежде всего хочу сказать, что я очень рад вас видеть."
    )
    parsed = parse_transcript_text(raw)
    assert parsed["mode"] == "prose"
    assert parsed["paragraphs"]
    assert not parsed["turns"]


def test_inline_speaker_turns_are_not_swallowed_by_previous_answer():
    raw = "\n\n".join(
        f"Question: Question {i}? Vladimir Putin: Answer {i}."
        for i in range(5)
    ) + "\n\nVladimir Putin: Closing remarks."
    parsed = parse_transcript_text(raw)
    assert parsed["mode"] == "dialogue"
    assert len(parsed["turns"]) == 11
    assert parsed["turns"][0]["text"] == "Question 0?"
    assert parsed["turns"][1]["text"] == "Answer 0."


def test_long_official_speaker_prefix_is_preserved():
    raw = "President of Russia Dmitry Medvedev: Welcome.\n\n" + "\n\n".join(
        f"Question: Question {i}?\n\nDmitry Medvedev: Answer {i}."
        for i in range(3)
    )
    parsed = parse_transcript_text(raw)
    assert parsed["turns"][0]["text"] == "Welcome."


def test_transcript_marks_missing_translation_and_gloss_rows(tmp_path, monkeypatch):
    import app as app_module
    import transcript_view as tv
    rel = "2026-09-07/mfa_7HsjWyFhUic.md"
    digests = tmp_path / "digests"
    (digests / "2026-09-07").mkdir(parents=True)
    (digests / rel).write_text(
        '---\ntitle: "Briefing"\ndate: "2026-09-07"\nsource: "https://www.youtube.com/watch?v=7HsjWyFhUic"\n---\n'
        "## Key Theme 1: Talks\n\nThe minister described the talks.\n",
        encoding="utf-8",
    )
    backfill = tmp_path / "backfill"
    backfill.mkdir()
    # Each paragraph is longer than transcript_view._PROSE_CHUNK so it renders as its own row.
    paragraphs = [(word + " абзац о переговорах. ") * 30 for word in ("Первый", "Второй", "Третий")]
    (backfill / "7HsjWyFhUic.txt").write_text("\n\n".join(paragraphs), encoding="utf-8")
    monkeypatch.setattr(app_module, "DIGESTS_DIR", digests)
    monkeypatch.setattr(tv, "DIGESTS_DIR", digests)
    monkeypatch.setattr(tv, "BACKFILL_DIR", backfill)
    monkeypatch.setattr(tv, "TRANSLATIONS_DIR", tmp_path / "translations")
    r = app.test_client().get("/transcript/" + rel)
    assert r.status_code == 200
    html = r.data.decode()
    assert "Translation coming" not in html
    assert "Translation pending" not in html
    assert "Theme summary" in html
    assert "The minister described the talks." in html


def test_parse_midru_question_with_translation_note():
    raw = (
        "Вопрос (перевод с английского): Добрый день. Я Рик Санчез.\n\n"
        "С.В.Лавров: За последние полтора месяца многие политики говорили.\n\n"
        "Вопрос (перевод с английского): Звучит так, что Вы обжигались.\n\n"
        "С.В.Лавров: В значительной степени да.\n\n"
        "Вопрос (перевод с английского): Ещё один вопрос о Европе.\n\n"
        "С.В.Лавров: Европа попала в собственную ловушку.\n"
    )
    parsed = parse_transcript_text(raw)
    assert parsed["mode"] == "dialogue"
    assert len(parsed["turns"]) >= 6
    assert parsed["turns"][0]["speaker"].startswith("Вопрос")
    assert "Лавров" in parsed["turns"][1]["speaker"]


def test_tucker_stenogram_keeps_en_mode_with_theme_nav():
    from app import parse_themes, _parse_fm
    from transcript_view import enrich_transcript_with_themes

    raw = Path("digests") / TUCKER_REL
    if not raw.is_file():
        return  # corpus may omit this digest in some checkouts
    _fm, body = _parse_fm(raw.read_text(encoding="utf-8"))
    themes = parse_themes(body) or []
    parsed = load_transcript(TUCKER_SRC, TUCKER_REL)
    enriched = enrich_transcript_with_themes(parsed, themes)
    assert enriched["en_mode"] == "stenogram"
    assert enriched["has_en"]
    pid = digest_public_id(TUCKER_REL)
    r = app.test_client().get(f"/t/{pid}")
    assert r.status_code == 200
    html = r.data.decode()
    assert "Русский" in html and "English" in html
    assert "ru-only" not in html
    assert "digest gloss" not in html.lower()


def test_transcript_404_without_backfill():
    # Public id that is valid hex but unknown
    r = app.test_client().get("/t/abcdef0123")
    assert r.status_code == 404


def test_translation_cache_matches_russian_and_survives_theme_enrichment(tmp_path, monkeypatch):
    import json
    import transcript_view as tv
    monkeypatch.setattr(tv, 'BACKFILL_DIR', tmp_path)
    monkeypatch.setattr(tv, 'TRANSLATIONS_DIR', tmp_path / 'translations')
    (tmp_path / 'abcdefghijk.txt').write_text('Решение ещё не принято.')
    parsed = tv.load_transcript('', 'abcdefghijk.md')
    ru = parsed['rows'][0]['ru']['text']
    tv.TRANSLATIONS_DIR.mkdir()
    cache = tv.TRANSLATIONS_DIR / 'abcdefghijk.txt.json'
    cache.write_text(json.dumps({tv.translation_key(ru): 'The decision has not yet been made.'}))
    parsed = tv.enrich_transcript_with_themes(tv.load_transcript('', 'abcdefghijk.md'), [{'n': 1, 'summary_en': 'A summary'}])
    assert parsed['rows'][0]['en']['text'] == 'The decision has not yet been made.'
    assert parsed['rows'][0]['en']['kind'] == 'generated'
    (tmp_path / 'abcdefghijk.txt').write_text('Решение принято.')
    assert tv.load_transcript('', 'abcdefghijk.md')['rows'][0]['en'] is None
    cache.write_text('{broken')
    assert tv.load_transcript('', 'abcdefghijk.md')['rows'][0]['en'] is None


def test_prose_companion_is_not_paired_by_independent_chunk_numbers(tmp_path, monkeypatch):
    import transcript_view as tv
    monkeypatch.setattr(tv, 'BACKFILL_DIR', tmp_path)
    monkeypatch.setattr(tv, 'TRANSLATIONS_DIR', tmp_path / 'translations')
    (tmp_path / 'abcdefghijk.txt').write_text('Первый русский абзац.\n\nВторой русский абзац.')
    (tmp_path / 'abcdefghijk.en.txt').write_text('First paragraph. The second paragraph has a different boundary.')
    parsed = tv.load_transcript('', 'abcdefghijk.md')
    assert not any(row.get('ru') and row.get('en') for row in parsed['rows'])
    assert parsed['rows'][-1]['en']['kind'] == 'unaligned'
    assert 'different boundary' in parsed['rows'][-1]['en']['text']


def test_unmatched_speakers_are_not_forced_into_a_translation_pair():
    from transcript_view import align_bilingual_rows
    ru = [{'speaker': 'В.Путин', 'text': 'Не принято.'}]
    en = [{'speaker': 'Sergey Lavrov', 'text': 'The proposal is accepted.'}]
    rows = align_bilingual_rows(ru, en)
    assert rows[0]['ru'] == ru[0] and rows[0]['en'] is None
    assert rows[1]['ru'] is None and rows[1]['en']['text'] == en[0]['text']
    assert rows[1]['en']['kind'] == 'unaligned'
    assert 'kind' not in en[0]


def test_digest_evidence_links_require_the_whole_original_russian_quote():
    import transcript_view as tv
    rows = [
        {'ru': {'text': 'Мы снизили выбросы на 15 процентов, но не прекратили производство.'}},
        {'ru': None, 'en': {'text': 'We ended production.'}},
    ]
    themes = [{'quotes': [
        {'ru': '«Мы снизили выбросы на 15 процентов»', 'en': 'We reduced emissions.'},
        {'ru': 'Мы снизили выбросы на 50 процентов', 'en': 'We reduced emissions.'},
        {'ru': '', 'en': 'We ended production.'},
        {'ru': 'Мы снизили выбросы на 15 процентов, но не прекратили экспорт.'},
    ]}]
    tv.map_digest_evidence({'rows': rows}, themes)
    assert themes[0]['evidence'][0]['anchor'] == 'tr-row-0'
    assert all(e['anchor'] is None for e in themes[0]['evidence'][1:])
    assert rows[1]['ru'] is None


def test_digest_evidence_footnotes_land_on_original_transcript_rows():
    import transcript_view as tv
    from flask import render_template
    themes = [{'n': 1, 'title_en': 'Energy', 'summary_en': 'An editorial summary',
               'quotes': [{'ru': 'Поставки газа выросли на 15 процентов.', 'en': 'Gas supplies rose by 15 percent.'}],
               'exchange_mode': 'none'}]
    parsed = {'rows': [{'ru': {'text': 'Поставки газа выросли на 15 процентов.', 'speaker': ''}, 'en': None}]}
    tv.map_digest_evidence(parsed, themes)
    with app.test_request_context():
        from bs4 import BeautifulSoup
        for template in ('digest.html', 'content.html'):
            soup = BeautifulSoup(render_template(template, fm={}, themes=themes, id='test-id', has_transcript=True), 'html.parser')
            link = soup.select_one('.evidence-footnotes a')
            assert link['href'] == '/t/test-id#tr-row-0'
        transcript = BeautifulSoup(render_template('transcript.html', rows=parsed['rows'], themes_nav=[]), 'html.parser')
        assert 'Поставки газа выросли на 15 процентов.' in transcript.select_one('#tr-row-0').get_text()


def test_digest_evidence_does_not_match_partial_numeric_tokens():
    import transcript_view as tv
    themes = [{'quotes': [{'ru': 'Поставка составляет 15'}]}]
    tv.map_digest_evidence({'rows': [{'ru': {'text': 'Поставка составляет 150 тонн.'}}]}, themes)
    assert themes[0]['evidence'][0]['anchor'] is None


def test_digest_evidence_follows_quotes_across_adjacent_russian_rows():
    import transcript_view as tv
    rows = [{'ru': {'text': 'Мы так и не избавились от примитивной структуры экономики'}},
            {'ru': {'text': 'от унизительной сырьевой зависимости.'}}]
    themes = [{'quotes': [{'ru': 'Мы так и не избавились от примитивной структуры экономики, от унизительной сырьевой зависимости'}]}]
    tv.map_digest_evidence({'rows': rows}, themes)
    assert themes[0]['evidence'][0]['anchor'] == 'tr-row-0'
    assert themes[0]['evidence'][0]['end_row'] == 1


def test_digest_evidence_does_not_join_unrelated_speakers_or_missing_russian():
    import transcript_view as tv
    quote = {'ru': 'Наша экономика развивается быстро'}
    for rows in ([{'ru': {'speaker': 'Первый', 'text': 'Наша экономика'}},
                  {'ru': {'speaker': 'Второй', 'text': 'развивается быстро'}}],
                 [{'ru': {'text': 'Наша экономика'}}, {'ru': None, 'en': {'text': 'Unknown original'}},
                  {'ru': {'text': 'развивается быстро'}}]):
        themes = [{'quotes': [quote]}]
        tv.map_digest_evidence({'rows': rows}, themes)
        assert themes[0]['evidence'][0]['anchor'] is None


def test_dialogue_preserves_unlabelled_opening_before_questions():
    raw = ('Уважаемые дамы и господа,\nВступительное заявление.\n'
           'Вопрос: Первый вопрос?\nС.В.Лавров: Первый ответ.\n'
           'Вопрос: Второй вопрос?\nС.В.Лавров: Второй ответ.\n'
           'Вопрос: Последний вопрос?\nС.В.Лавров: Последний ответ.')
    parsed = parse_transcript_text(raw)
    assert parsed['mode'] == 'dialogue'
    assert parsed['turns'][0] == {'speaker': '', 'text': 'Уважаемые дамы и господа, Вступительное заявление.'}
    assert parsed['turns'][1]['text'] == 'Первый вопрос?'
    assert parsed['turns'][-1]['text'] == 'Последний ответ.'


def test_unlabelled_openings_are_not_paired_by_missing_speaker():
    from transcript_view import align_bilingual_rows
    ru = [{'speaker': '', 'text': 'Решение не принято.'}, {'speaker': 'Вопрос', 'text': 'Почему?'}]
    en = [{'speaker': '', 'text': 'An unrelated opening.'}, {'speaker': 'Question', 'text': 'Why?'}]
    rows = align_bilingual_rows(ru, en)
    assert rows[0] == {'ru': ru[0], 'en': None}
    assert rows[1]['ru'] is None
    assert rows[1]['en']['text'] == 'An unrelated opening.'
    assert rows[1]['en']['kind'] == 'unaligned'
    assert rows[2] == {'ru': ru[1], 'en': en[1]}


def test_official_dialogue_labels_allow_spaces_before_colon():
    raw = '\n'.join(f'Вопрос : Вопрос {i}?\nС.В. Лавров : Ответ {i}.' for i in range(3))
    parsed = parse_transcript_text(raw)
    assert parsed['mode'] == 'dialogue'
    assert len(parsed['turns']) == 6
    assert parsed['turns'][1] == {'speaker': 'С.В. Лавров', 'text': 'Ответ 0.'}


def test_exact_russian_cache_overrides_role_only_companion_without_losing_english(tmp_path, monkeypatch):
    import json
    import transcript_view as tv
    monkeypatch.setattr(tv, 'BACKFILL_DIR', tmp_path)
    monkeypatch.setattr(tv, 'TRANSLATIONS_DIR', tmp_path / 'translations')
    (tmp_path / 'abcdefghijk.txt').write_text('В.Путин: Спасибо.\nМ.Рыбакова: Вопрос.\nВ.Путин: Ответ.\nМ.Рыбакова: Еще вопрос.\nВ.Путин: Еще ответ.')
    (tmp_path / 'abcdefghijk.en.txt').write_text('Vladimir Putin: An unrelated long answer.\nMaria Rybakova: Question.\nVladimir Putin: Answer.\nMaria Rybakova: Another question.\nVladimir Putin: Another answer.')
    before = tv.load_transcript('', 'abcdefghijk.md')
    ru = before['rows'][0]['ru']['text']
    tv.TRANSLATIONS_DIR.mkdir()
    (tv.TRANSLATIONS_DIR / 'abcdefghijk.txt.json').write_text(json.dumps({tv.translation_key(ru): 'Thank you.'}))
    parsed = tv.load_transcript('', 'abcdefghijk.md')
    assert parsed['rows'][0]['en'] == {'speaker': 'В.Путин', 'text': 'Thank you.', 'kind': 'generated'}
    assert parsed['rows'][1] == before['rows'][1]
    assert parsed['rows'][-1] == {'ru': None, 'en': {'speaker': 'Vladimir Putin', 'text': 'An unrelated long answer.', 'kind': 'unaligned'}}
    assert parsed['en_mode'] == 'unaligned_companion'


def test_shifted_same_role_dialogue_is_exposed_without_deleting_english(tmp_path, monkeypatch):
    import transcript_view as tv
    monkeypatch.setattr(tv, 'BACKFILL_DIR', tmp_path)
    monkeypatch.setattr(tv, 'TRANSLATIONS_DIR', tmp_path / 'translations')
    russian = "\n".join(
        f"В.Путин: {'Кратко.' if i % 2 == 0 else 'Длинный русский ответ ' * 40}"
        for i in range(6)
    )
    english = "\n".join(
        f"Vladimir Putin: {'Brief.' if i % 2 else 'A long English answer ' * 40}"
        for i in range(7)
    )
    (tmp_path / 'abcdefghijk.txt').write_text(russian)
    (tmp_path / 'abcdefghijk.en.txt').write_text(english)
    parsed = tv.load_transcript('', 'abcdefghijk.md')
    assert parsed['rows'][0]['ru']['text'] == 'Кратко.'
    assert not any(row.get('ru') and row.get('en') for row in parsed['rows'])
    assert any(
        row.get('en') and row['en'].get('kind') == 'unaligned' and 'A long English answer' in row['en']['text']
        for row in parsed['rows']
    )
    assert parsed['en_mode'] == 'unaligned_companion'


def test_extreme_native_length_mismatch_keeps_neighboring_russian_rows(tmp_path, monkeypatch):
    import transcript_view as tv
    monkeypatch.setattr(tv, 'BACKFILL_DIR', tmp_path)
    monkeypatch.setattr(tv, 'TRANSLATIONS_DIR', tmp_path / 'translations')
    russian, english = [], []
    for i in range(6):
        if i == 3:
            russian.append('В.Путин: Да.')
            english.append('Vladimir Putin: ' + ('Unrelated military answer. ' * 30))
        else:
            russian.append(f'В.Путин: Ответ номер {i} остаётся на своём месте в стенограмме.')
            english.append(f'Vladimir Putin: Answer number {i} stays in its stenogram place.')
    (tmp_path / 'abcdefghijk.txt').write_text("\n".join(russian))
    (tmp_path / 'abcdefghijk.en.txt').write_text("\n".join(english))
    parsed = tv.load_transcript('', 'abcdefghijk.md')
    assert parsed['rows'][3]['ru']['text'] == 'Да.'
    assert parsed['rows'][3]['en'] is None
    assert 'номер 4' in parsed['rows'][4]['ru']['text']
    assert parsed['rows'][4]['en']['text'] == 'Answer number 4 stays in its stenogram place.'
    assert parsed['rows'][-1]['ru'] is None
    assert parsed['rows'][-1]['en']['kind'] == 'unaligned'
    assert 'Unrelated military answer.' in parsed['rows'][-1]['en']['text']


def test_known_shifted_official_dialogues_keep_russian_anchors_and_companion_text():
    from transcript_view import BACKFILL_DIR, align_bilingual_rows, load_transcript, parse_transcript_text
    source = BACKFILL_DIR / 'Oc1iSlcHPY0.official.ru.txt'
    if not source.is_file():
        return
    russian = parse_transcript_text(source.read_text(encoding='utf-8'))
    english = parse_transcript_text((BACKFILL_DIR / 'Oc1iSlcHPY0.en.txt').read_text(encoding='utf-8'))
    aligned = align_bilingual_rows(russian['turns'], english['turns'])
    loaded = load_transcript('https://www.youtube.com/watch?v=Oc1iSlcHPY0', 'Oc1iSlcHPY0.md')
    for index, row in enumerate(aligned):
        assert (loaded['rows'][index].get('ru') or {}).get('text') == (row.get('ru') or {}).get('text')
    bear = next(row for row in loaded['rows'] if row.get('ru') and 'он и есть медведь' in row['ru']['text'])
    assert bear.get('en') is None or bear['en'].get('kind') == 'generated'
    assert any(
        row.get('en') and row['en'].get('kind') == 'unaligned' and 'eagle' in row['en']['text'].lower()
        for row in loaded['rows']
    )
    direct_source = BACKFILL_DIR / '5BcgogS1zlY.official.ru.txt'
    if not direct_source.is_file():
        return
    direct = load_transcript('https://www.youtube.com/watch?v=5BcgogS1zlY', '5BcgogS1zlY.md')
    for row in direct['rows']:
        original = (row.get('ru') or {}).get('text', '')
        companion = row.get('en')
        if original in {'Спасибо.', 'Да.', 'Нет.'} and companion and companion.get('kind') != 'generated':
            assert len(companion['text']) < 400
