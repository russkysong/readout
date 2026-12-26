"""Famous / iconic quote detection for digest highlights.

Matches curated political catchphrases (RU + EN needles) against script quotes.
Short maxims with high-signal markers are also flagged. Used at display time
and for dashboard filter/search — no re-digest needed.
"""
from __future__ import annotations

import re
from functools import lru_cache

# id, display label (EN), optional RU label, needles (lowercase), max quote length (None = any)
# Prefer distinctive lines over high-frequency policy jargon (e.g. bare "multipolarity").
_FAMOUS_CATALOG: list[dict] = [
    {
        "id": "kto_ne_s_nami",
        "label": "Who is not with us…",
        "label_ru": "Кто не с нами…",
        "needles": (
            "кто не с нами, тот против",
            "кто не с нами — тот против",
            "кто не с нами тот против",
            "who is not with us is against",
            "not with us is against us",
        ),
    },
    {
        "id": "bit_pervym",
        "label": "Strike first",
        "label_ru": "Бить надо первым",
        "needles": (
            "бить надо первым",
            "драка неизбежна",
            "if a fight is inevitable",
            "strike first",
        ),
    },
    {
        "id": "mochit_v_sortire",
        "label": "In the outhouse",
        "label_ru": "Мочить в сортире",
        "needles": ("мочить в сортире", "в сортире", "whack them in the outhouse"),
    },
    {
        "id": "pobeda_za_nami",
        "label": "Victory will be ours",
        "label_ru": "Победа будет за нами",
        "needles": (
            "победа будет за нами",
            "победа за нами",
            "victory will be ours",
            "victory is ours",
        ),
        "max_len": 120,
    },
    {
        "id": "my_preduprezhdali",
        "label": "We warned you",
        "label_ru": "Мы предупреждали",
        "needles": (
            "мы предупреждали, нас не послушали",
            "мы предупреждали нас не послушали",
            "мы предупреждали",
            "нас не послушали",
            "we warned",
            "they did not listen",
        ),
        "max_len": 160,
    },
    {
        "id": "krasnaya_liniya",
        "label": "Red line",
        "label_ru": "Красная линия",
        "needles": ("красная линия", "красные линии", "red line", "red lines"),
        "max_len": 140,
    },
    {
        "id": "sravnyat_s_zemlyoy",
        "label": "Raze to the ground",
        "label_ru": "Сравнять с землёй",
        "needles": (
            "сравнять с землёй",
            "сравнять с землей",
            "сровнять с землёй",
            "сровнять с землей",
            "raze to the ground",
            "level to the ground",
        ),
    },
    {
        "id": "gebbels_lozh",
        "label": "Goebbels / big lie",
        "label_ru": "Ложь Геббельса",
        "needles": ("геббельс", "goebbels", "невероятнее ложь", "the bigger the lie"),
    },
    {
        "id": "bezopasnost_nedelima",
        "label": "Indivisible security",
        "label_ru": "Безопасность неделима",
        "needles": (
            "безопасность неделима",
            "неделимой безопасности",
            "indivisible security",
            "security is indivisible",
        ),
        "max_len": 200,
    },
    {
        "id": "vosem_let",
        "label": "Eight years",
        "label_ru": "Восемь лет",
        "needles": (
            "восемь лет",
            "8 лет",
            "долгие восемь лет",
            "for eight years",
            "eight years",
        ),
        "max_len": 160,
    },
    {
        "id": "do_poslednego",
        "label": "To the last Ukrainian",
        "label_ru": "До последнего",
        "needles": (
            "до последнего украин",
            "до последней украин",
            "to the last ukrainian",
            "fight to the last",
        ),
    },
    {
        "id": "ne_nachinali",
        "label": "We did not start this",
        "label_ru": "Не мы начали",
        "needles": (
            "не мы начали",
            "мы не начинали",
            "не начинали эту",
            "we did not start",
            "we never started this",
        ),
        "max_len": 140,
    },
    {
        "id": "gotovy_k_peregovoram",
        "label": "Ready for talks",
        "label_ru": "Готовы к переговорам",
        "needles": (
            "никогда не отказывались от переговоров",
            "готовы к переговорам",
            "ready for negotiations",
            "never refused negotiations",
            "never refused to negotiate",
        ),
        "max_len": 160,
    },
    {
        "id": "sankcionnyj_put",
        "label": "Sanctions path is not ours",
        "label_ru": "Санкционный путь — не наш",
        "needles": (
            "санкционный путь — это не наш",
            "санкционный путь - это не наш",
            "санкционный путь это не наш",
            "sanctions path is not our",
        ),
    },
    {
        "id": "pravila_osnovannye",
        "label": "Rules-based order",
        "label_ru": "Порядок, основанный на правилах",
        "needles": (
            "rules-based order",
            "rules based order",
            "порядок, основанный на правилах",
            "порядок основанный на правилах",
            "так называемый порядок",
        ),
        "max_len": 180,
    },
    {
        "id": "kollektivnyj_zapad_short",
        "label": "Collective West",
        "label_ru": "Коллективный Запад",
        "needles": ("коллективный запад", "collective west"),
        "max_len": 90,  # only punchy lines, not long digressions
    },
    {
        "id": "mnogopolyarnost_short",
        "label": "Multipolarity",
        "label_ru": "Многополярность",
        "needles": ("многополярн", "multipolar"),
        "max_len": 80,
    },
    {
        "id": "denacifikaciya_short",
        "label": "Denazification",
        "label_ru": "Денацификация",
        "needles": ("денацификац", "denazif"),
        "max_len": 140,
    },
    {
        "id": "kto_s_mechom",
        "label": "Whoever comes with a sword",
        "label_ru": "Кто с мечом к нам придёт",
        "needles": (
            "кто с мечом к нам",
            "кто к нам с мечом",
            "comes with a sword",
            "come at us with a sword",
        ),
    },
    {
        "id": "net_i_byt_ne_mozhet",
        "label": "There is none and cannot be",
        "label_ru": "Нет и быть не может",
        "needles": ("нет и быть не может", "there is no and cannot be", "none and there cannot be"),
        "max_len": 120,
    },
]

def _norm(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"“”„‘’']", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def match_famous(ru: str, en: str = "", *, enforce_max_len: bool = True) -> dict | None:
    """Return {id, label, label_ru} if quote matches the iconic catalog, else None.

    Catalog-only (no free heuristic) so ★ stays rare and meaningful.
    Extend `_FAMOUS_CATALOG` when a new catchphrase is worth highlighting.
    max_len applies to the index scan (punchy fragments only). The reading
    stage passes enforce_max_len=False so the same line still gets a badge
    when the extracted quote is a bit longer than the fragment.
    """
    ru = (ru or "").strip()
    en = (en or "").strip()
    if not ru and not en:
        return None
    blob = _norm(f"{ru} {en}")
    nlen = len(ru) or len(en)

    for entry in _FAMOUS_CATALOG:
        max_len = entry.get("max_len")
        if enforce_max_len and max_len is not None and nlen > max_len:
            continue
        for needle in entry["needles"]:
            if _norm(needle) in blob:
                return {
                    "id": entry["id"],
                    "label": entry["label"],
                    "label_ru": entry.get("label_ru") or entry["label"],
                }
    return None


def tag_quote(q: dict) -> dict:
    """Copy quote dict and attach famous metadata if matched."""
    out = dict(q)
    hit = match_famous(q.get("ru") or "", q.get("en") or "", enforce_max_len=False)
    if hit:
        out["famous"] = True
        out["famous_id"] = hit["id"]
        out["famous_label"] = hit["label"]
        out["famous_label_ru"] = hit["label_ru"]
    else:
        out["famous"] = False
    return out


def tag_quotes(quotes: list[dict]) -> list[dict]:
    """Badge catalog hits on the stage. One badge per famous id per digest."""
    seen: set[str] = set()
    out: list[dict] = []
    for q in quotes:
        tagged = tag_quote(q)
        fid = tagged.get("famous_id")
        if tagged.get("famous") and fid in seen:
            tagged = dict(q)
            tagged["famous"] = False
        elif tagged.get("famous") and fid:
            seen.add(fid)
        out.append(tagged)
    return out


@lru_cache(maxsize=4)
def catalog_needles() -> tuple[str, ...]:
    """All catalog needles for light body scans (index filter)."""
    out: list[str] = []
    for e in _FAMOUS_CATALOG:
        out.extend(e["needles"])
    return tuple(out)


def scan_body_famous(body: str, limit: int = 6) -> list[dict]:
    """Light scan of quoted fragments in a digest body for index/filter."""
    found: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r'[«"“]([^»"”]{12,220})[»"”]', body or ""):
        ru = m.group(1).strip()
        hit = match_famous(ru)
        if not hit:
            continue
        key = hit["id"] + "|" + ru[:40].lower()
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "ru": ru,
            "famous_id": hit["id"],
            "famous_label": hit["label"],
            "famous_label_ru": hit["label_ru"],
        })
        if len(found) >= limit:
            break
    return found
