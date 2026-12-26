"""retag_keywords must leave a YAML block-list `keywords:` untouched."""
from scripts.repair.retag_keywords import retag_text


def test_block_list_keywords_untouched():
    text = '---\ntitle: "T"\nkeywords:\n  - "Putin"\n  - "EEF 2026"\n---\n\nBody\n'
    new, _ = retag_text(text)
    assert 'keywords:\n  - "Putin"\n  - "EEF 2026"\n' in new


def test_inline_keywords_still_retagged_with_quotes_kept():
    text = '---\nkeywords: "Russia, Russia"\n---\n'
    new, _ = retag_text(text)
    assert new.startswith('---\nkeywords: "')
    assert new.count('"') == 2
