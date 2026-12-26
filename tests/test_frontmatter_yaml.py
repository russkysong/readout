"""All digest frontmatter must be valid YAML (prevents broken title quotes)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DIGESTS = ROOT / "digests"


def _digest_files() -> list[Path]:
    files = []
    for f in DIGESTS.rglob("*.md"):
        if f.name.endswith(".bak"):
            continue
        if any("_replaced" in part for part in f.parts):
            continue
        files.append(f)
    return sorted(files)


def _frontmatter(text: str) -> str | None:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    return text[4:end]


@pytest.mark.parametrize("path", _digest_files(), ids=lambda p: str(p.relative_to(DIGESTS)))
def test_frontmatter_is_valid_yaml(path: Path) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    fm = _frontmatter(text)
    assert fm is not None, f"{path}: missing --- frontmatter ---"
    data = yaml.safe_load(fm)
    assert isinstance(data, dict), f"{path}: frontmatter did not parse to a mapping"
    assert data.get("title"), f"{path}: missing title"
    assert data.get("source"), f"{path}: missing source"
    # title_en optional historically, but if present must be non-empty string
    if "title_en" in data:
        assert isinstance(data["title_en"], str) and data["title_en"].strip(), (
            f"{path}: empty title_en"
        )
