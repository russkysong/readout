"""readoutrussia states translations + summaries (not 'glosses') in prompts, UI, meta, docs."""
import re
from pathlib import Path

import analyzer

ROOT = Path(__file__).resolve().parents[1]
TITLE = "readoutrussia: English Digests of Russian Official Statements"
DESC = "readoutrussia publishes free English summaries and translations of official Russian statements from the Kremlin and the Foreign Ministry, beside the Russian originals, with source links and topic pages."


def test_prompts_ask_for_translations_not_glosses():
    for p in (analyzer._PROMPT_EN, analyzer._PROMPT_RU):
        assert "gloss" not in p.lower()
    assert "faithful translations" in analyzer._PROMPT_EN
    assert "summaries" in analyzer._PROMPT_EN and "summaries" in analyzer._PROMPT_RU


def test_templates_and_docs_have_no_gloss_wording():
    for f in ["templates/index.html", "templates/transcript.html", "templates/digest.html",
              "README.md"]:
        text = (ROOT / f).read_text(encoding="utf-8")
        # internal code identifiers (not reader-facing wording) are exempt
        for ident in ("cleanEnGloss", "gloss_normalize", "clean_en_gloss", "digest_gloss", "tr-en-gloss", "kind == 'gloss'"):
            text = text.replace(ident, "")
        assert not re.search(r"gloss", text, re.I), f
        assert "unofficial" not in text.lower(), f


def test_index_meta():
    html = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    assert "<title>readoutrussia: English Digests of Russian Official Statements</title>" in html
    assert f'<meta name="description" content="{DESC}">' in html
    assert f'<meta property="og:title" content="{TITLE}">' in html
    assert f'<meta property="og:description" content="{DESC}">' in html
    assert f'<meta name="twitter:title" content="{TITLE}">' in html
    assert f'<meta name="twitter:description" content="{DESC}">' in html
    assert 'class="agenda-intro"' in html
