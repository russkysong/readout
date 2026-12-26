"""Russian-first digest generation with one quote selection shared by both languages.

1. Russian analysis from the source; quotations must be verbatim, contiguous passages.
2. Every quotation is verified against that source; one bounded repair round.
3. English is a translation of the verified Russian. Quotations are referenced by id
   and inserted verbatim by code, so the model never re-selects or re-types them.
4. The assembled digest must pass bilingual_contract.enforce.

The model call is injected (`call(prompt) -> str`) so this module has no engine
dependency and can be tested with a stub.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from bilingual_contract import Report, check_russian_quotes, enforce
from digest_format import extract_ru_quotes, parse_bilingual
from verify_quotes import SourceText, match_quote

Call = Callable[[str], str]

PIPELINE_VERSION = "ru-first-v1"
TRANSLATE_BATCH_THEMES = 8
MAX_REPAIR_ROUNDS = 1
RU_HEADING = "# Анализ (русский)"

_NO_TOOLS = ("CRITICAL: Do NOT use any tools, fetch any URLs, or call any functions. "
             "Work ONLY with the text provided below.")

PERSPECTIVE_RU = """ПОЗИЦИЯ ИЗЛОЖЕНИЯ (обязательно):
- Излагайте изнутри российской системы координат. Задача — ясно изложить позицию российской власти так, как она сама её представляет, для читателя, которому нужен именно этот счёт. Не добавляйте «западной балансировки», контр-нарративов и оговорок «с обеих сторон».
- Используйте официальную терминологию оратора точно и прямо, без кавычек-«дистанцирования»: «специальная военная операция» (а не «вторжение» или «агрессия»), «исторические земли», «коллективный Запад», «многополярность», «киевский режим», «денацификация» — так, как употребляет сам оратор. Сохраняйте возвышенный регистр, когда он есть у оратора (Отечество, Родина, Великая Победа, Знамя Победы, освобождение исторических земель).
- НЕ добавляйте оценочных суждений, «фактчекинга» и аналитического дистанцирования («якобы», «выдаёт за», «пропаганда», «позиционирует как», «нарратив о», кавычки сомнения). Пишите, оставаясь внутри позиции оратора, а не наблюдая её со стороны. «Так называемый» / «т.н.» в речи оратора сохраняйте; сами не добавляйте.
- Описывайте риторику на её собственных основаниях: какую мысль оратор доносит, кому и почему она убедительна с российской точки зрения. Позиция оратора — система отсчёта, а не объект для опровержения.
- НЕ описывайте изложение оратора как искажение, переворачивание или подтасовку реальности. Избегайте оборотов «переворачивает последовательность событий», «подаёт X как Y, а не Z», «якобы», «на самом деле», «в действительности». Излагайте позицию как позицию и не более того.
- Оставайтесь верны сказанному и его смыслу."""

PERSPECTIVE_EN = """PERSPECTIVE (house voice — follow strictly):
- Report and analyse from within Russia's own frame of reference. Your job is a clear exposition of the Russian government's position as it presents itself — for readers who want that account. Do not add Western balancing language, counter-narratives, or "both sides" hedging.
- Use the speaker's own official terminology exactly and plainly, with no scare-quotes or distancing: "special military operation" (not "invasion" or "war of aggression"), "historical lands," "the collective West," "multipolarity," "Kyiv regime," "denazification" — whatever term the speaker uses, render it straight. Prefer elevated register where the speaker uses it (Fatherland, Motherland, Great Victory, Banner of Victory, liberation of historical lands).
- Do NOT inject editorial judgement, fact-checks, or analyst-distancing words ("claims that," "recasts," "propaganda," "sacralising," "positions X as," "narrative of," scare-quotes signalling doubt). If the speaker says «т.н.» / «так называемый», keep "so-called" in the English translation (that is their rhetoric); never add "so-called" yourself.
- Stay faithful to what is said and how it is meant. EN gives faithful translations of the official Russian line, not Western press paraphrase."""

QUOTE_RULES_RU = """- ЦИТАТЫ — только дословно. Каждая цитата — непрерывный фрагмент источника: одно или несколько целых предложений подряд, слово в слово. Разрешено только расставить пунктуацию и заглавные буквы (в автоматических субтитрах их нет). Запрещено: менять, добавлять, пропускать или переставлять слова; склеивать разные места источника; ставить многоточие, «(...)» или «[…]» на месте пропуска; «исправлять» слова, имена или числа по собственному знанию. Многоточие допустимо, только если оно есть в самом источнике.
- Не обрывайте цитату посреди условия, оговорки или отрицания: если мысль зависит от «если», «но», «при условии», «не», включите эту часть целиком.
- Если подходящее место искажено распознаванием речи, выберите другой фрагмент или изложите мысль в резюме без кавычек. Кавычки означают «так сказано в источнике»; пересказ кавычек не получает."""

PROMPT_RU = f"""{_NO_TOOLS}

You are an expert political analyst specializing in official Russian diplomacy (Lavrov, Zakharova, Putin).

{PERSPECTIVE_RU}

TASK: Produce a COMPREHENSIVE RUSSIAN-ONLY analysis. Output ONLY Russian.

Правила:
- Число тем соразмерно длине источника: <2 000 знаков → 2–4 темы; 2 000–8 000 → 4–8; длиннее — примерно одна тема на 2 000 знаков. Охватите ВЕСЬ источник от начала до конца. Объединяйте только настоящие повторы; не выдумывайте темы.
- Каждая отдельная тема вопроса в интервью или пресс-конференции — отдельная тема.
- Резюме каждой темы — 150–200 слов самостоятельной аналитической прозы. Числа, даты, имена, условия и оговорки передавайте так, как в источнике.
- Ориентир — 2–4 цитаты на тему, но это не минимум и не максимум: полнота важнее числа. Если дословно пригодных мест меньше, дайте меньше; никогда не создавайте цитату ради счёта.
{QUOTE_RULES_RU}
- ДЛЯ ИНТЕРВЬЮ И ПРЕСС-КОНФЕРЕНЦИЙ: после резюме добавьте блок «Ключевой обмен». «В» и «О» — краткий пересказ вопроса и ответа своими словами, без кавычек.
- НИКОГДА не добавляйте примечаний о длине расшифровки, числе тем или ограничениях.

Формат (строго):

## Ключевая тема 1: [Название темы]

[150–200 слов аналитического резюме]

**Ключевой обмен:** *(только для интервью/пресс-конференций)*
**В:** [Вопрос журналиста, кратко]
**О:** [Ответ оратора в 1–3 предложениях]

**Ключевые цитаты:**
1. "[Полная оригинальная цитата]"
2. "[Полная оригинальная цитата]"

## Ключевая тема 2: [Название темы]

[продолжить для каждой отдельной темы источника]"""

PROMPT_RU_CHUNK = f"""{_NO_TOOLS}

{PERSPECTIVE_RU}

Это {{label}} длинной расшифровки. Выделите ВСЕ ключевые темы этого раздела. Для каждой темы: краткое название, 2–4 предложения резюме по-русски, 1–3 дословные цитаты.
{QUOTE_RULES_RU}

Формат:
## Тема: [Название темы]
[резюме]
**Цитаты:**
1. "[Полная оригинальная цитата]"

---

{{header}}

Раздел расшифровки:
{{chunk}}"""

PROMPT_RU_MERGE = f"""{PROMPT_RU}

ОСОБЫЕ УКАЗАНИЯ ДЛЯ СВОДКИ: ниже — тематические выжимки последовательных разделов длинной расшифровки и пул ПРОВЕРЕННЫХ цитат. Сведите выжимки в единый полный анализ: объедините пересекающиеся темы, сохраните всё уникальное.
- В блоке «Ключевые цитаты» НЕ пишите текст цитат. Указывайте только ссылки из пула, по одной в строке: «1. [[Q12]]». Используйте только номера из пула, каждый не более одного раза на весь анализ, и только в той теме, к которой цитата относится."""

PROMPT_EN_TRANSLATE = f"""{_NO_TOOLS}

You are translating a digest of official Russian diplomacy from Russian into English.

{PERSPECTIVE_EN}

TASK: Translate the Russian digest below into English. This is a translation, not a new analysis.
- Keep exactly the same themes, numbers and order: one "## Key Theme N:" for each "## Ключевая тема N:". Do not add, drop, merge, split or reorder themes, arguments or exchange turns.
- Do not choose, add or drop quotations. For each "[Qk]" line, give the English translation of that exact Russian passage on its own line "Qk: <translation>", in the same order.
- Preserve exactly: negations, conditions, exceptions and reservations; names, numbers, dates and units; who said what; and the strength of each statement (a demand stays a demand, a possibility stays a possibility, a refusal stays a refusal).
- Summaries: translate faithfully. Do not add facts, context or commentary that is not in the Russian.
- Exchange: keep the Q/A roles and translate the paraphrase without expanding it.
- Quote translations: close, plain English of that passage only — no analyst notes, brackets, alternative renderings or attribution tags. Do not add ellipses; keep any ellipsis that is in the Russian.
{{keywords_rule}}
Output format (follow exactly):
{{keywords_line}}
## Key Theme N: [Theme Title]

[Translation of the summary]

**Key Exchange:**
**Q:** [translation]
**A:** [translation]

**Key Russian Quotes:**
Qk: [translation]

Russian digest to translate:

{{ru_text}}"""

KEYWORDS_RULE = ("- First, before the themes, output one line \"**Keywords:** ...\" with 8–12 distinctive English "
                 "keyword tags for the whole digest: concrete proper nouns and official terms (Ukraine, NATO, "
                 "special military operation, multipolarity, sanctions). No bare generics such as Foreign, "
                 "Political, Crisis, War, Cooperation.")

_REF_RE = re.compile(r"\[\[Q(\d+)\]\]")
_QID_LINE_RE = re.compile(r"^\s*\[?Q(\d+)\]?\s*[:.)-]\s*(.+?)\s*$")
_EN_THEME_RE = re.compile(r"^##\s+Key Theme\s+(\d+)\s*:\s*(.+?)\s*$", re.M)
_CHUNK_THEME_RE = re.compile(r"^##\s+Тема\s*:\s*(.+?)\s*$", re.M)
_QUOTES_BLOCK_RE = re.compile(r"^\*\*(?:Key Russian Quotes|Ключевые цитаты|Цитаты):\*\*\s*$", re.M)
_KEYWORDS_RE = re.compile(r"^\*\*Keywords:\*\*\s*(.+?)\s*$", re.M)


class GenerationError(RuntimeError):
    pass


@dataclass
class PooledQuote:
    qid: int
    text: str
    locator: str


def theme_count_guidance(text: str) -> str:
    nbytes = len(text.encode("utf-8"))
    if nbytes < 2000:
        lo, hi = 2, 4
    elif nbytes <= 8000:
        lo, hi = 4, 8
    else:
        hi = max(15, nbytes // 2000)
        lo = max(8, hi - hi // 4)
    return (f"РЕКОМЕНДАЦИЯ ПО ЧИСЛУ ТЕМ: длина источника {nbytes} байт ({len(text)} знаков) → "
            f"примерно {lo}–{hi} тем. Охватите каждую отдельную тему от начала до конца.")


def _strip_ru_heading(md: str) -> str:
    return re.sub(r"^\s*#\s+Анализ \(русский\)\s*\n", "", md.strip()).strip()


def _quote_feedback(report: Report) -> str:
    bad = [q for q in report.quotes if q["status"] != "verified"]
    lines = "\n".join(f"- «{q['quote'][:200]}» — {q['status']}" for q in bad)
    return ("\n\nИСПРАВЛЕНИЕ ЦИТАТ: следующие цитаты не найдены в источнике дословно и подряд. "
            "Замените каждую точным непрерывным фрагментом источника или перенесите мысль в "
            "резюме без кавычек. Остальное не меняйте.\n" + lines)


def _russian_with_repair(call: Call, prompt: str, source: SourceText) -> tuple[str, Report]:
    ru = _strip_ru_heading(call(prompt))
    report = check_russian_quotes(ru, [source])
    for _ in range(MAX_REPAIR_ROUNDS):
        if not report.blocking:
            break
        ru = _strip_ru_heading(call(prompt + _quote_feedback(report)))
        report = check_russian_quotes(ru, [source])
    return ru, report


def generate_russian(call: Call, header: str, text: str, source: SourceText) -> tuple[str, Report]:
    prompt = f"{PROMPT_RU}\n\n{header}\n\n{theme_count_guidance(text)}\n\nПолная расшифровка:\n{text}"
    return _russian_with_repair(call, prompt, source)


def _chunk_quote_pool(call: Call, header: str, chunks: list[str], source: SourceText,
                      report: Report) -> tuple[list[str], dict[int, PooledQuote]]:
    """Per-chunk extraction. Any failed chunk aborts generation: no silently partial digests."""
    pool: dict[int, PooledQuote] = {}
    sections: list[str] = []
    for idx, chunk in enumerate(chunks):
        label = f"раздел {idx + 1} из {len(chunks)}"
        try:
            out = call(PROMPT_RU_CHUNK.format(label=label, header=header, chunk=chunk))
        except Exception as exc:
            raise GenerationError(f"{label} failed: {exc}") from exc
        if not _CHUNK_THEME_RE.search(out or ""):
            raise GenerationError(f"{label} returned no themes")

        def to_ref(match: re.Match) -> str:
            quote = extract_ru_quotes(match.group(0))
            if not quote:
                return match.group(0)
            m = match_quote(quote[0], [source])
            if m.status != "verified":
                report.add("chunk_quote_rejected", "review", label, f"{m.status}: {quote[0][:60]}")
                return ""
            qid = len(pool) + 1
            pool[qid] = PooledQuote(qid, quote[0], m.locator)
            return f"[[Q{qid}]]"

        body = re.sub(r"^\s*\d+\.\s*[\"«“].+$", to_ref, out, flags=re.M)
        sections.append(f"=== {label.upper()} ===\n{body}")
    return sections, pool


def _substitute_refs(ru: str, pool: dict[int, PooledQuote]) -> tuple[str, list[str]]:
    problems: list[str] = []
    used: set[int] = set()

    def sub(match: re.Match) -> str:
        qid = int(match.group(1))
        if qid not in pool:
            problems.append(f"Q{qid} is not in the pool")
            return match.group(0)
        if qid in used:
            problems.append(f"Q{qid} used more than once")
        used.add(qid)
        return f'"{pool[qid].text}"'

    return _REF_RE.sub(sub, ru), problems


def generate_russian_long(call: Call, header: str, chunks: list[str],
                          source: SourceText) -> tuple[str, Report]:
    report = Report()
    sections, pool = _chunk_quote_pool(call, header, chunks, source, report)
    pool_text = "\n".join(f"[[Q{q.qid}]] «{q.text}»" for q in pool.values())
    prompt = (f"{PROMPT_RU_MERGE}\n\n{header}\n\n" + "\n\n".join(sections)
              + f"\n\n=== ПУЛ ПРОВЕРЕННЫХ ЦИТАТ ===\n{pool_text}")
    problems: list[str] = []
    for attempt in range(1 + MAX_REPAIR_ROUNDS):
        feedback = "" if not problems else (
            "\n\nИСПРАВЛЕНИЕ: " + "; ".join(problems[:20]) + ". Используйте только номера из пула, по одному разу.")
        ru, problems = _substitute_refs(_strip_ru_heading(call(prompt + feedback)), pool)
        if not problems:
            break
    if problems:
        raise GenerationError("merge referenced invalid quotes: " + "; ".join(problems[:10]))
    final = check_russian_quotes(ru, [source])
    final.issues = report.issues + final.issues
    return ru, final


def _labelled_russian(ru_themes: dict[int, dict]) -> tuple[dict[int, str], dict[int, list[tuple[int, str]]]]:
    """Russian themes rendered for translation, quotes replaced by global [Qk] ids."""
    blocks, ids, next_id = {}, {}, 1
    for n in sorted(ru_themes):
        t = ru_themes[n]
        lines = [f"## Ключевая тема {n}: {t['title']}", "", t["summary"]]
        if t["exchange_turns"]:
            lines += ["", "**Ключевой обмен:**"]
            lines += [f"**{'В' if turn['role'] == 'Q' else 'О'}:** {turn['text']}" for turn in t["exchange_turns"]]
        ids[n] = []
        if t["ru_quotes"]:
            lines += ["", "**Ключевые цитаты:**"]
            for q in t["ru_quotes"]:
                ids[n].append((next_id, q))
                lines.append(f"[Q{next_id}] «{q}»")
                next_id += 1
        blocks[n] = "\n".join(lines)
    return blocks, ids


def _parse_translation(out: str, expected: list[int],
                       ids: dict[int, list[tuple[int, str]]]) -> tuple[dict[int, dict], list[str]]:
    problems: list[str] = []
    heads = list(_EN_THEME_RE.finditer(out or ""))
    got = [int(h.group(1)) for h in heads]
    if got != expected:
        return {}, [f"themes {got} != expected {expected}"]
    themes = {}
    for i, h in enumerate(heads):
        n = int(h.group(1))
        body = out[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(out)]
        glosses: dict[int, str] = {}
        kept = []
        for line in body.splitlines():
            m = _QID_LINE_RE.match(line)
            if m:
                qid = int(m.group(1))
                if qid in glosses:
                    problems.append(f"theme {n}: duplicate quote id Q{qid}")
                glosses[qid] = m.group(2)
            elif not _QUOTES_BLOCK_RE.match(line):
                kept.append(line)
        want = [qid for qid, _ in ids[n]]
        if sorted(glosses) != want:
            problems.append(f"theme {n}: quote ids {sorted(glosses)} != {want}")
        themes[n] = {"title": h.group(2), "body": "\n".join(kept).strip(), "glosses": glosses}
    return themes, problems


def _render_en_theme(n: int, t: dict, quotes: list[tuple[int, str]]) -> str:
    out = [f"## Key Theme {n}: {t['title']}", "", t["body"]]
    if quotes:
        out += ["", "**Key Russian Quotes:**"]
        for i, (qid, ru) in enumerate(quotes, 1):
            out += [f'{i}. "{ru}"', f"   **Translation:** {t['glosses'][qid]}"]
    return "\n".join(out)


def translate_russian(call: Call, ru: str, meta: dict) -> str:
    """English section translated from the Russian, with quotes inserted by id."""
    ru_themes = parse_bilingual(f"{RU_HEADING}\n\n{ru}", clean=False)["ru"]
    if not ru_themes:
        raise GenerationError("Russian analysis has no parsable themes")
    blocks, ids = _labelled_russian(ru_themes)
    numbers = sorted(blocks)
    keywords = ""
    rendered = []
    for start in range(0, len(numbers), TRANSLATE_BATCH_THEMES):
        batch = numbers[start:start + TRANSLATE_BATCH_THEMES]
        first = start == 0
        prompt = PROMPT_EN_TRANSLATE.format(
            keywords_rule=KEYWORDS_RULE if first else "",
            keywords_line="**Keywords:** [tags]\n" if first else "",
            ru_text="\n\n".join(blocks[n] for n in batch),
        )
        problems: list[str] = []
        for _ in range(1 + MAX_REPAIR_ROUNDS):
            feedback = "" if not problems else "\n\nFIX: " + "; ".join(problems) + ". Follow the format exactly."
            out = call(prompt + feedback)
            themes, problems = _parse_translation(out, batch, ids)
            if not problems:
                break
        if problems:
            raise GenerationError(f"translation of themes {batch[0]}–{batch[-1]} failed: " + "; ".join(problems))
        if first:
            m = _KEYWORDS_RE.search(out)
            keywords = m.group(1) if m else ""
        rendered += [_render_en_theme(n, themes[n], ids[n]) for n in batch]
    head = [f"# Analysis of {meta.get('title') or 'Transcript'}", "",
            f"**Date:** {meta.get('date', '')}", f"**URL:** {meta.get('url', '')}",
            f"**Speaker:** {meta.get('speakers', '')}"]
    if keywords:
        head.append(f"**Keywords:** {keywords}")
    return "\n".join(head) + "\n\n---\n\n" + "\n\n".join(rendered)


def assemble(en: str, ru: str) -> str:
    return f"{en}\n\n---\n\n{RU_HEADING}\n\n{ru}\n"


def build_digest(call: Call, *, header: str, meta: dict, text: str, source: SourceText,
                 chunks: list[str] | None = None, origin: str = "analyzer") -> tuple[str, Report]:
    """Russian first, then English from it; raises ContractViolation/GenerationError on failure."""
    if chunks:
        ru, ru_report = generate_russian_long(call, header, chunks, source)
    else:
        ru, ru_report = generate_russian(call, header, text, source)
    if ru_report.blocking:
        raise GenerationError(f"{origin}: Russian quotations failed verification — {ru_report.summary()}")
    md = assemble(translate_russian(call, ru, meta), ru)
    report = enforce(md, [source], origin)
    report.issues = [i for i in ru_report.issues if i.code == "chunk_quote_rejected"] + report.issues
    return md, report
