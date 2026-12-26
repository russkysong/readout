"""Russian-first pipeline + bilingual contract, with a stubbed model (no network)."""
import pytest

from bilingual_contract import check_russian_quotes, check_short_edition, validate_digest
from digest_pipeline import GenerationError, build_digest
from verify_quotes import SourceText

SOURCE = (
    "Мы готовы к диалогу, но только на равноправной основе. "
    "Договор СНВ-3 истекает в 2026 году. "
    "Мы не будем первыми размещать ракеты средней дальности, если США не разместят их в Европе."
)
STITCHED = "Мы готовы к диалогу... на равноправной основе"
Q1 = "Мы готовы к диалогу, но только на равноправной основе."
Q2 = "Договор СНВ-3 истекает в 2026 году."
Q3 = "Мы не будем первыми размещать ракеты средней дальности, если США не разместят их в Европе."
META = {"title": "Брифинг", "date": "2026-01-01", "url": "https://mid.ru/x", "speakers": "Лавров"}


def _ru(first_quote: str) -> str:
    return (
        "## Ключевая тема 1: Диалог\n\nРоссия открыта к диалогу на равных.\n\n"
        f'**Ключевые цитаты:**\n1. "{first_quote}"\n\n'
        "## Ключевая тема 2: Договор и ракеты\n\nСрок договора истекает в 2026 году.\n\n"
        f'**Ключевые цитаты:**\n1. "{Q2}"\n2. "{Q3}"\n'
    )


EN_OK = (
    "**Keywords:** New START, INF, dialogue\n\n"
    "## Key Theme 1: Dialogue\n\nRussia is open to dialogue on an equal footing.\n\n"
    "**Key Russian Quotes:**\nQ1: We are ready for dialogue, but only on an equal footing.\n\n"
    "## Key Theme 2: Treaty and missiles\n\nThe treaty expires in 2026.\n\n"
    "**Key Russian Quotes:**\nQ2: The New START treaty expires in 2026.\n"
    "Q3: We will not be the first to deploy intermediate-range missiles unless the US deploys them in Europe.\n"
)


class Stub:
    def __init__(self, ru_first=STITCHED, ru_repair=Q1, en=EN_OK):
        self.ru_first, self.ru_repair, self.en = ru_first, ru_repair, en
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> str:
        if "Russian digest to translate" in prompt:
            self.calls.append("en")
            return self.en
        if "ИСПРАВЛЕНИЕ ЦИТАТ" in prompt:
            self.calls.append("ru_repair")
            return _ru(self.ru_repair)
        self.calls.append("ru")
        return _ru(self.ru_first)


def _build(stub, **kw):
    return build_digest(stub, header="URL: x", meta=META, text=SOURCE,
                        source=SourceText.from_text("official_text", "src", SOURCE), **kw)


def test_stitched_quote_is_repaired_then_english_translates_same_quotes():
    stub = Stub()
    md, report = _build(stub)
    assert stub.calls == ["ru", "ru_repair", "en"]
    assert not report.blocking
    assert f'1. "{Q1}"\n   **Translation:** We are ready' in md
    assert STITCHED not in md
    assert "**Keywords:** New START, INF, dialogue" in md
    assert not validate_digest(md, [SourceText.from_text("official_text", "s", SOURCE)]).blocking


def test_unrepaired_stitched_quote_blocks_generation():
    with pytest.raises(GenerationError, match="quote_omission"):
        _build(Stub(ru_repair=STITCHED))


def test_translation_that_drops_a_theme_is_rejected():
    en_one_theme = EN_OK.split("## Key Theme 2")[0]
    with pytest.raises(GenerationError, match="themes"):
        _build(Stub(ru_first=Q1, en=en_one_theme))


def test_translation_missing_a_quote_id_is_rejected():
    with pytest.raises(GenerationError, match="quote ids"):
        _build(Stub(ru_first=Q1, en=EN_OK.replace("Q3: We will not", "We will not")))


def test_translation_cannot_repeat_a_quote_id_with_conflicting_glosses():
    with pytest.raises(GenerationError, match="duplicate quote id"):
        _build(Stub(ru_first=Q1, en=EN_OK.replace("Q1: We are ready", "Q1: We are not ready.\nQ1: We are ready")))


def test_failed_chunk_aborts_long_generation():
    def call(prompt):
        raise RuntimeError("rate limited")
    with pytest.raises(GenerationError, match="раздел 1 из 2 failed"):
        _build(call, chunks=[SOURCE[:60], SOURCE[50:]])


def test_long_path_uses_only_verified_pool_quotes_verbatim():
    def call(prompt):
        if "Russian digest to translate" in prompt:
            return EN_OK
        if "ПУЛ ПРОВЕРЕННЫХ ЦИТАТ" in prompt:
            assert "Выдуманная" not in prompt
            return (
                "## Ключевая тема 1: Диалог\n\nРоссия открыта к диалогу на равных.\n\n"
                "**Ключевые цитаты:**\n1. [[Q1]]\n\n"
                "## Ключевая тема 2: Договор и ракеты\n\nСрок договора истекает в 2026 году.\n\n"
                "**Ключевые цитаты:**\n1. [[Q2]]\n2. [[Q3]]\n"
            )
        return (f'## Тема: Всё\nРезюме.\n**Цитаты:**\n1. "{Q1}"\n2. "Выдуманная фраза про переговоры."\n'
                f'3. "{Q2}"\n4. "{Q3}"\n')
    md, report = _build(call, chunks=[SOURCE])
    assert f'1. "{Q1}"' in md and "[[Q" not in md
    assert any(i.code == "chunk_quote_rejected" for i in report.issues)


def test_contract_flags_editorial_ellipsis_unmatched_theme_and_selection_mismatch():
    md = (
        "## Key Theme 1: A\n\nSummary (...) here.\n\n**Key Russian Quotes:**\n"
        f'1. "{Q1}"\n   **Translation:** We are ready.\n\n'
        "## Key Theme 2: B\n\nSummary 2026.\n\n---\n\n# Анализ (русский)\n\n"
        f'## Ключевая тема 1: А\n\nРезюме.\n\n**Ключевые цитаты:**\n1. "{Q2}"\n'
    )
    codes = {i.code for i in validate_digest(md).blocking}
    assert {"editorial_omission_marker", "unmatched_theme", "quote_selection_mismatch"} <= codes


def test_contract_screens_number_drift_between_quote_and_gloss():
    md = (
        f'## Key Theme 1: A\n\nS.\n\n**Key Russian Quotes:**\n1. "{Q2}"\n'
        "   **Translation:** The treaty expires in 2025.\n\n---\n\n# Анализ (русский)\n\n"
        f'## Ключевая тема 1: А\n\nР.\n\n**Ключевые цитаты:**\n1. "{Q2}"\n'
    )
    report = validate_digest(md)
    assert not report.blocking
    assert any(i.code == "number_mismatch" and i.severity == "review" for i in report.issues)


def test_partial_quote_match_blocks():
    near = "Мы готовы к переговорам, но только на равноправной основе."
    report = check_russian_quotes(_ru(near), [SourceText.from_text("official_text", "src", SOURCE)])
    assert [q["status"] for q in report.quotes][0] == "partial"
    assert "quote_partial" in {i.code for i in report.blocking}


def test_short_edition_may_drop_quotes_but_not_alter_them():
    full = (f'## Key Theme 1: A\n\nS.\n\n**Key Russian Quotes:**\n1. "{Q1}"\n   **Translation:** Ready.\n'
            f'2. "{Q2}"\n   **Translation:** Expires.\n\n---\n\n# Анализ (русский)\n\n'
            f'## Ключевая тема 1: А\n\nР.\n\n**Ключевые цитаты:**\n1. "{Q1}"\n2. "{Q2}"\n')
    dropped = full.replace(f'2. "{Q2}"\n   **Translation:** Expires.\n', "")
    assert not check_short_edition(full, dropped).blocking
    altered = dropped.replace("Translation:** Ready.", "Translation:** Not ready.")
    assert {i.code for i in check_short_edition(full, altered).blocking} == {"edition_unit_not_in_full"}


def test_introduced_ellipsis_and_official_sentence_fragment_block_acceptance():
    for quote, code in ((Q1.replace("готовы", "готовы…"), "ellipsis_not_in_source"),
                        ("к диалогу, но только на равноправной основе", "quote_fragment")):
        report = check_russian_quotes(_ru(quote), [SourceText.from_text("official_text", "src", SOURCE)])
        assert code in {i.code for i in report.blocking}


def test_quote_order_and_exchange_turns_must_correspond():
    md, _ = _build(Stub(ru_first=Q1))
    changed = md.replace(f'1. "{Q2}"\n2. "{Q3}"', f'1. "{Q3}"\n2. "{Q2}"')
    assert "quote_selection_mismatch" in {i.code for i in validate_digest(changed).blocking}
    changed = md.replace("**Key Russian Quotes:**", "**Key Exchange:**\n**Q:** Question.\n**A:** Answer.\n\n**Key Russian Quotes:**", 1)
    changed = changed.replace("**Ключевые цитаты:**", "**Ключевой обмен:**\n**О:** Ответ.\n\n**Ключевые цитаты:**", 1)
    assert "exchange_mismatch" in {i.code for i in validate_digest(changed).blocking}


@pytest.mark.parametrize("quote, altered, code", [
    (Q1, Q1.replace("готовы", "готовы…"), "ellipsis_not_in_source"),
    ("Показатель достиг 10,5 процента.", "Показатель достиг 105 процента.", "quote_partial"),
])
def test_russian_copy_cannot_hide_changes_behind_verified_english_copy(quote, altered, code):
    md = (f'## Key Theme 1: A\n\nS.\n\n**Key Russian Quotes:**\n1. "{quote}"\n'
          '   **Translation:** A translation.\n\n# Анализ (русский)\n\n'
          f'## Ключевая тема 1: А\n\nР.\n\n**Ключевые цитаты:**\n1. "{altered}"\n')
    report = validate_digest(md, [SourceText.from_text("official_text", "s", quote)])
    assert {"quote_selection_mismatch", code} <= {i.code for i in report.blocking}


def test_quote_selection_allows_caption_punctuation_and_capitalization():
    md, _ = _build(Stub(ru_first=Q1))
    en, ru = md.split("# Анализ (русский)", 1)
    ru = ru.replace(Q1, Q1.lower().replace(",", "").replace(".", ""))
    assert not validate_digest(en + "# Анализ (русский)" + ru,
                               [SourceText.from_text("official_text", "s", SOURCE)]).blocking


def test_duplicate_theme_is_not_silently_overwritten():
    md, _ = _build(Stub(ru_first=Q1))
    md = md.replace("## Key Theme 2:", "## Key Theme 1:")
    assert "theme_numbering" in {i.code for i in validate_digest(md).blocking}


def test_short_edition_cannot_change_title_or_truncate_exchange():
    md, _ = _build(Stub(ru_first=Q1))
    altered = md.replace("Ключевая тема 1: Диалог", "Ключевая тема 1: Отказ")
    assert "edition_title_divergent" in {i.code for i in check_short_edition(md, altered).blocking}
    full = md.replace("**Key Russian Quotes:**", "**Key Exchange:**\n**Q:** Question.\n**A:** Conditional answer.\n\n**Key Russian Quotes:**", 1)
    altered = full.replace("Conditional answer.", "Different answer.")
    assert "edition_exchange_divergent" in {i.code for i in check_short_edition(full, altered).blocking}


def test_empty_source_blocks_generation_even_when_themes_have_no_quotes():
    from bilingual_contract import ContractViolation, enforce
    md = "## Key Theme 1: A\n\nSummary.\n\n# Анализ (русский)\n\n## Ключевая тема 1: А\n\nРезюме."
    with pytest.raises(ContractViolation, match="no_source"):
        enforce(md, [SourceText.from_text("cached_text_unlabelled", "empty", "")], "test")


def test_status_endpoint_survives_unavailable_process_inspection(monkeypatch):
    import app
    monkeypatch.setattr(app, "_load_index", lambda: [])
    def denied(*args, **kwargs):
        raise PermissionError("process inspection unavailable")
    monkeypatch.setattr(app.subprocess, "run", denied)
    with app.app.test_client() as client:
        response = client.get("/status")
    assert response.status_code == 200
    assert response.get_json()["pipeline_running"] is None
