"""Found-but-not-digested talks are listed, merged across runs, and dropped once digested."""
from analyzer import DigestEngineUnavailable
import discover


def _item(url, title="Итоги года с Владимиром Путиным", date="2026-12-10"):
    return {"url": url, "title": title, "date": date, "category": "putin_direct_line",
            "slug": "kremlin", "duration": "3:58:48", "chars": 186275}


def test_pending_merges_and_drops_digested(tmp_path):
    j, m = tmp_path / "pending.json", tmp_path / "pending.md"
    a = "https://www.youtube.com/watch?v=fUdngzk2R7o"
    b = "https://m.mid.ru/ru/press_service/minister_speeches/2171820/"
    out = discover.write_pending([_item(a)], [], json_path=j, md_path=m)
    assert [r["url"] for r in out] == [a]
    # a second run (other channel file) adds its own item and keeps the first
    out = discover.write_pending([_item(b, "Выступление С.Лаврова", "2026-12-05")], [], json_path=j, md_path=m)
    assert {r["url"] for r in out} == {a, b}
    assert "Итоги года с Владимиром Путиным" in m.read_text(encoding="utf-8")
    # once a digest with that source exists, the item leaves the list
    out = discover.write_pending([], [{"source": a}], json_path=j, md_path=m)
    assert [r["url"] for r in out] == [b]


def test_note_pending_only_for_missing_digest_model():
    discover._PENDING.clear()
    data = {"title": "T", "date": "2026-12-10", "text": "x" * 10, "duration": "1:00:00"}
    discover.note_pending(RuntimeError("yt-dlp failed"), data, url="u1", category="c", slug="s")
    assert discover._PENDING == []
    discover.note_pending(DigestEngineUnavailable("no model"), data, url="u2", category="c", slug="s")
    assert [p["url"] for p in discover._PENDING] == ["u2"]
    discover._PENDING.clear()
