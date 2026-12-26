"""`pair:` frontmatter links an article digest and the video digest of the same event."""
import app as app_mod


def test_pair_links_label_by_type_and_skip_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DIGESTS_DIR", tmp_path)
    (tmp_path / "2026-06-16").mkdir()
    (tmp_path / "2026-06-16/mfa_v.md").write_text('---\ntype: "video"\n---\nx', encoding="utf-8")
    (tmp_path / "2026-06-16/midru_a.md").write_text('---\ntype: "speech"\n---\nx', encoding="utf-8")
    links = app_mod._pair_links("2026-06-16/mfa_v.md, 2026-06-16/midru_a.md, missing.md, ../escape.md")
    assert [l["label"] for l in links] == ["Video version", "Article version"]
    assert links[0]["id"] == app_mod.digest_public_id("2026-06-16/mfa_v.md")
    assert app_mod._pair_links("") == []
