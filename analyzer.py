import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from digest_pipeline import PIPELINE_VERSION, build_digest
from verify_quotes import SourceText

DEFAULT_STATE_PATH = "state.json"
VALIDATION_DIR = Path("output") / "validation"

# Subprocess timeouts (seconds). Bound yt-dlp/ffmpeg/ffprobe so an unattended
# run can't wedge forever on a hung network fetch or media probe.
_YTDLP_META_TIMEOUT = 120        # metadata / caption listing (quick network call)
_YTDLP_SUBS_TIMEOUT = 300        # subtitle download
_YTDLP_DOWNLOAD_TIMEOUT = 3600   # full audio download (may be multi-hour source)
_FFPROBE_TIMEOUT = 120           # container/duration probe (fast, local)
_FFMPEG_TIMEOUT = 900            # per decoding-window extraction (local transcode)

# transcript_status of text that is only YouTube captions (auto or uploaded), checked by nobody.
UNVERIFIED_CAPTIONS = "unverified_captions"

_WHISPER_CACHE_DIR = Path(".cache_whisper")
_WHISPER_REVIEW_DIR = Path("output") / "whisper_review"  # failed the screen; not a transcript
_WINDOW_STEP = 20 * 60      # seconds between decoding-window starts
_WINDOW_OVERLAP = 60        # shared by neighbours; longer than any Whisper segment (30 s)
_MIN_AUDIO_SHARE = 0.9      # downloaded audio / published duration
_MIN_TRANSCRIPT_CHARS = 300
_MIN_CYRILLIC_SHARE_MIXED = 0.5  # a non-Russian window was detected: still mostly Russian
_PARAGRAPH_GAP_SECONDS = 1.5
_PARAGRAPH_MAX_CHARS = 700
# Same limits as the no-captions screen in scripts/fetch/whisper_transcribe.py
# (tests/test_transcript_fallback.py fails if the two drift apart).
_MIN_CYRILLIC_SHARE = 0.9
_MIN_WORDS_PER_MIN = 30
_MAX_REPEATED_SHARE = 0.15
_MAX_GAP_SECONDS = 90
_MAX_GAP_SHARE = 0.05
_MAX_SUSPECT_SHARE = 0.03
_SUSPECT_COMPRESSION_RATIO = 2.4
_SUSPECT_AVG_LOGPROB = -1.0
_SUSPECT_NO_SPEECH_PROB = 0.6


def _probe_duration_seconds(media_path: str) -> float:
    """Media duration in seconds via ffprobe.

    Raises RuntimeError (not an opaque JSONDecodeError) on timeout, non-zero
    exit, empty output, or unparseable metadata so callers fail/skip clearly.
    """
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", media_path],
            capture_output=True, text=True, timeout=_FFPROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"ffprobe timed out after {_FFPROBE_TIMEOUT}s: {media_path}") from e
    if probe.returncode != 0 or not (probe.stdout or "").strip():
        raise RuntimeError(
            f"ffprobe failed (rc={probe.returncode}, empty={not (probe.stdout or '').strip()}): {media_path}"
        )
    try:
        return float(json.loads(probe.stdout)["format"]["duration"])
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
        raise RuntimeError(f"could not parse duration from ffprobe output: {media_path}") from e


def _safe_text(el) -> str | None:
    if not el:
        return None
    txt = el.get_text(" ", strip=True)
    return txt or None


def _extract_from_soup(soup: BeautifulSoup) -> tuple[str, str, str]:
    title = (
        _safe_text(soup.find("h1"))
        or _safe_text(soup.find("div", class_="article__title"))
        or _safe_text(soup.find("title"))
        or "Untitled Transcript"
    )

    date = (
        _safe_text(soup.find("div", class_="photo-content__date"))
        or _safe_text(soup.find("span", class_="photo-content__date"))
        or _safe_text(soup.find("div", class_="article__date"))
        or _safe_text(soup.find("time"))
        or "No date found"
    )

    article = (
        soup.find("div", class_="article-content")
        or soup.find("div", class_="article__text")
        or soup.find("div", class_="page-article__text")
        or soup.find("div", class_="content")
        or soup.find("article")
    )
    if article:
        text = article.get_text(separator="\n\n", strip=True)
    else:
        paragraphs = soup.find_all("p")
        text = "\n\n".join(
            p.get_text(strip=True) for p in paragraphs if p.get_text(strip=True)
        )

    return title, date, (text or "").strip()


def _extract_speakers(text: str) -> list[str]:
    if not text:
        return []
    matches = re.findall(r"\b([А-ЯЁ]\.[А-ЯЁ]\.[А-ЯЁ][а-яё]+)\s*:", text)
    speakers: list[str] = []
    for m in matches:
        if m not in speakers:
            speakers.append(m)
    return speakers[:6]


def _postprocess_result(md: str) -> str:
    return md or ""


def _yaml_escape(s: str) -> str:
    s = (s or "").replace("\n", " ").strip()
    s = s.replace('"', '\\"')
    return f'"{s}"'


def _normalize_date_for_frontmatter(date_str: str) -> str:
    s = (date_str or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    # DD.MM.YYYY (mid.ru format)
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    if re.match(r"^\d{2}:\d{2}:\d{2}$", s):
        return ""
    s2 = s.replace(" ", " ").strip()
    m = re.search(r"\b(\d{1,2})\s+([А-Яа-яёЁ]+)\s+(\d{4})\b", s2)
    if m:
        day, mon, year = int(m.group(1)), m.group(2).lower(), int(m.group(3))
        months = {
            "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
            "мая": 5, "июня": 6, "июля": 7, "августа": 8,
            "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
        }
        if mon in months:
            return f"{year:04d}-{months[mon]:02d}-{day:02d}"
    return s


_SKIP_KEYWORDS = [
    "церемони", "возложен", "венок", "венка",  # wreath-laying ceremonies
    "наград", "вручен",                          # award ceremonies
    "открыти", "открыл",                         # openings
    "принял участие в",                          # "participated in" (event, not press)
    "посетил", "посещени",                        # site visits
    "статья министра", "статья мид",             # written op-eds (not spoken transcripts)
    "поздравлени",                               # congratulatory messages
    # NOTE: "встреч" and "переговор" removed — they appear in press conference titles
]

# Kremlin-channel-only skip list (scope knob). Applied ONLY when channel_slug==
# 'kremlin' so it can't re-break Lavrov (whose "встреч"/"переговор" were deliberately
# removed above). INTENTIONALLY EMPTY: bilateral meeting openers ("Беседа с…",
# "Встреча с…") are diplomatic signaling worth keeping — filter at view-time in the
# dashboard rather than discarding at ingest. Add a keyword here (e.g. "беседа с")
# to start dropping bilateral meetings. (Off by default.)
_KREMLIN_MEETING_SKIP: list[str] = []


# Medvedev is tracked as a speaker. Only forms where he is the one
# talking: «Дмитрий Медведев …», «Интервью Дмитрия Медведева», «Д.Медведев». «Встреча с
# Медведевым» / «Медведеву» is someone else meeting or addressing him, so not his talk.
_MEDVEDEV_SPEAKS = re.compile(
    r"(?<![а-яё])медведев(?![а-яё])"
    r"|(?:дмитрия|д\.\s?(?:а\.\s?)?)\s*медведева(?![а-яё])"
    r"|\bmedvedev\b"
)
_MEDVEDEV_ADDRESSEE = re.compile(r"\bwith (?:dmitry |d\. )?medvedev\b")


def detect_category(title: str, url: str = "", channel_slug: str = "") -> str:
    """Classify content into one of 9 target categories or 'other'.

    channel_slug: the YouTube channel slug (e.g. 'kremlin', 'mfa'). Kremlin YT
    titles are event-centric ("Ответы на вопросы журналистов", "Беседа с…") and
    rarely name Putin, so without this hint every Kremlin video would fall through
    to 'other' and be skipped. When slug=='kremlin', assume the speaker is Putin
    unless the title explicitly names Lavrov/Zakharova.
    """
    t = (title + " " + url).lower()

    # Skip ceremonies, visits, and non-press events
    if any(x in t for x in _SKIP_KEYWORDS):
        return "other"

    # Kremlin-only: skip bilateral meeting openers (scope knob — see _KREMLIN_MEETING_SKIP).
    if channel_slug == "kremlin" and any(x in t for x in _KREMLIN_MEETING_SKIP):
        return "other"

    # Kremlin channel: speaker is Putin unless explicitly named otherwise.
    is_putin     = channel_slug == "kremlin" or any(x in t for x in ["путин", "putin"])
    is_zakharova = any(x in t for x in ["захаров", "zakharov"])
    _is_deputy = any(x in t for x in ["заместител", "замминистр", "deputy"])
    is_lavrov    = any(x in t for x in ["лавров", "lavrov"]) or (
        not _is_deputy and any(x in t for x in [
            "министра иностранных дел российской",   # Lavrov by title (Russian MFA only)
            "министра иностранных дел россии",
            "глава мид",
        ])
    )
    is_qa = any(x in t for x in [
        "ответы на вопрос", "ответ на вопрос",
        "подход к сми", "вопросы сми",
        "прямая линия", "direct line",
    ])
    is_interview = any(x in t for x in [
        "интервью", "interview",
        "вопросы программы", "программе", "программы",
    ])
    # When Zakharova's name is the spokesperson role (not just mentioned as context),
    # she must take priority even if Lavrov is also mentioned (e.g. "Ответ Захаровой на вопрос о переговорах Лаврова").
    # Heuristic: "официального представителя" or "spokesperson" signals Zakharova is the speaker.
    _zakharova_is_speaker = is_zakharova and any(x in t for x in [
        "официального представителя", "spokesperson", "spokeswoman",
    ])
    if _zakharova_is_speaker:
        if is_qa:        return "zakharova_qa"
        if is_interview: return "zakharova_interview"
        return "zakharova_briefing"
    # Check Lavrov before Putin — "Путин" often appears in TV show names (e.g. «Москва. Кремль. Путин»)
    # when Lavrov is the one being interviewed, so explicit Lavrov mention takes priority.
    if is_lavrov:
        if is_qa:        return "lavrov_qa"
        if is_interview: return "lavrov_interview"
        return "lavrov_briefing"
    if is_zakharova:
        if is_qa:        return "zakharova_qa"
        if is_interview: return "zakharova_interview"
        return "zakharova_briefing"
    # Medvedev, unless Putin is also named (then it is Putin's event with Medvedev present).
    if (_MEDVEDEV_SPEAKS.search(t) and not _MEDVEDEV_ADDRESSEE.search(t)
            and not any(x in t for x in ["путин", "putin"])):
        if is_qa:        return "medvedev_qa"
        if is_interview: return "medvedev_interview"
        return "medvedev_briefing"
    if is_putin:
        # Direct Line / «Итоги года» is its own category
        if any(x in t for x in ["прямая линия", "direct line", "итоги года с владимиром путиным"]):
            return "putin_direct_line"
        if is_qa:        return "putin_qa"
        if is_interview: return "putin_interview"
        return "putin_briefing"
    return "other"


# Format genres for dashboard filters (orthogonal to speaker).
# meeting = bilateral with a foreign counterpart (only if country is resolvable)
# briefing = prepared remarks, MFA briefing, statements
# interview = sit-down interview / programme
# qa = answers to media / Q&A / direct line / press conference Q&A
_FORMAT_MEETING_SIGNAL = [
    "совместная пресс", "совместной пресс", "joint press",
    "переговоры с", "переговоров с", "после переговоров",
    "в ходе переговоров", "в ходе встречи с", "в ходе беседы",
    "беседа с", "беседы с",
    "talks with", "negotiations with", "bilateral",
    "opening remarks at talks", "opening statement at talks",
    "opening remarks at negotiations", "opening statement at meeting with",
    "press conference with", "пресс-конференция с",
    "africa trip", "африканская поездка",
    "саммит россия", "russia–", "russia-", "россия –", "россия-",
]
_FORMAT_INTERVIEW = [
    "интервью", "interview",
    "вопросы программы", "программе «", "программы «",
    "телеканалу", "телеканалам", "газете", "блогерам",
]
_FORMAT_QA = [
    "ответы на вопрос", "ответ на вопрос", "ответы на вопросы",
    "подход к сми", "вопросы сми", "на вопросы сми",
    "прямая линия", "direct line",
    "ответы на вопросы журналист", "answers to media",
    "ответы журналист", "q&a", " qna",
    "пресс-конференция по итогам",  # big year-end often Q&A heavy
    "большой пресс-конференции",
    "annual press conference", "ежегодная пресс",
]
# Domestic / non-diplomatic "meeting with" noise → never Meeting
_FORMAT_DOMESTIC = [
    "выпускник", "graduates", "молодых учён", "young scientists",
    "молодых предприним", "young entrepreneurs", "лидеры россии",
    "конгресса молодых", "congress of young",
    "мгимо", "mgimo", "первокурсник", "freshmen",
    "членов правительства", "members of the government",
    "ветеранам", "veterans and volunteers",
    "информагентств", "news agencies", "business leaders",
    "ассоциаци", "association of", "european business",
    "с журналист", "with journalists", "meeting with journalists",
    "активом", "единой россии", "united russia",
    "селигер", "seliger", "форума", "forum",
    "аеб", " aeb", "молодых пред", "инженерами",
    "по итогам 7", "по итогам 8", "по итогам 2",  # year-end / UNGA wraps
    "по итогам деятельности", "по итогам визита", "по итогам пребывания",
    "по итогам недели", "following the g20", "brics summit outcomes",
    "annual press", "ежегодная пресс", "итогам года", "итогам 20",
]


# Country / org for Meeting chips. Title/display first; keywords only as fallback.
# Order matters for overlapping needles (Nigeria before Niger).
_COUNTERPART_NEEDLES: list[tuple[str, tuple[str, ...]]] = [
    ("Turkey", ("turkey", "turkish", "türkiye", "турц", "fidan", "cavusoglu", "çavuşoğlu")),
    ("Belarus", ("belarus", "белорус", "minsk", "минск", "lukashenko", "ryzhenkov", "рыженков")),
    ("Syria", ("syria", "сирия", "сирии", "сирию", "сирией", "сириею", "сирий", "al-shibani", "mikdad", "мигдад", "muallem", "муаллем", "jaafari", "джаафари")),
    ("Iran", ("iran", "иран", "abdollahian", "zarif", "тегеран", "tehran")),
    ("China", ("china", "chinese", "кита", "пекин", "beijing", "wang yi")),
    ("India", ("india", "indian", "инди", "jaishankar", "new delhi")),
    ("Egypt", ("egypt", "egyptian", "египт", "abdelatty", "cairo", "каир")),
    ("Ukraine", ("ukraine", "ukrainian", "украин", "kyiv", "киев", "kuleba")),
    ("USA", ("united states", "u.s.", "сша", "kerry", "blinken", "tillerson", "тиллерсон")),
    ("UK", ("united kingdom", "britain", "british", "великобритан", "liz truss")),
    ("Germany", ("germany", "german", "герман", "baerbock", "steinmeier", "штайнмайер", "gabriel", "габриэл", " maas", "berlin", "берлин")),
    ("France", ("france", "french", "франц", "paris", "париж")),
    ("Italy", ("italy", "italian", "итал", "di maio")),
    ("Japan", ("japan", "japanese", "япон", "kishida", "кисид")),
    ("Uganda", ("uganda", "уганд", "museveni", "мусевен", "entebbe", "энтебб")),
    ("Bolivia", ("bolivia", "болив", "morales", "моралес")),
    ("Hungary", ("hungary", "hungarian", "венгр", "szijjártó", "szijjarto", "budapest")),
    ("Poland", ("poland", "polish", "польш")),
    ("Finland", ("finland", "finnish", "финлянд", "soini", "tuomioja", "haavisto", "туомиойи")),
    ("Sweden", ("sweden", "swedish", "швец", "wallström", "wallstrom")),
    ("Switzerland", ("switzerland", "swiss", "швейцар", "burkhalter", "cassis")),
    ("Greece", ("greece", "greek", "грец")),
    ("Serbia", ("serbia", "serbian", "серби", "dacic", "dačić")),
    ("Bosnia", ("bosnia", "босн", "dodik", "sarajevo")),
    ("Croatia", ("croatia", "croatian", "хорват", "grlić", "grlic")),
    ("Jordan", ("jordan", "иордан", "safadi", "сафади")),
    ("Kuwait", ("kuwait", "кувейт", "al-sabah", "ас-сабах")),
    ("Chile", ("chile", "chilean", "чили", "muñoz", "munoz")),
    ("Austria", ("austria", "austrian", "австр", "kneissl", "кнайсль")),
    ("Armenia", ("armenia", "armenian", "армен", "yerevan", "ереван", "simonyan")),
    ("Azerbaijan", ("azerbaijan", "azerbaijani", "азербайдж", "bayramov", "baku", "баку")),
    ("Kazakhstan", ("kazakhstan", "казахстан", "astana")),
    ("Kyrgyzstan", ("kyrgyz", "киргиз")),
    ("Uzbekistan", ("uzbekistan", "узбек")),
    ("Tajikistan", ("tajik", "таджик")),
    ("Turkmenistan", ("turkmen", "туркмен", "meredov")),
    ("Mongolia", ("mongolia", "монгол")),
    ("Pakistan", ("pakistan", "пакистан", "ishaq dar")),
    ("Afghanistan", ("afghanistan", "афганист", "muttaqi", "moscow format")),
    ("Saudi Arabia", ("saudi", "саудов", "bin farhan")),
    ("UAE", ("uae", "emirates", "эмират")),
    ("Qatar", ("qatar", "катар")),
    ("Bahrain", ("bahrain", "бахрейн", "al-zayani", "al zayani")),
    ("Oman", ("oman", "оман", "albusaidi")),
    ("Palestine", ("palestine", "palestinian", "палестин")),
    ("Israel", ("israel", "israeli", "израил")),
    ("Lebanon", ("lebanon", "lebanese", "ливан", "bassil")),
    ("Libya", ("libya", "libyan", "ливи", "siala", "bukadum")),
    ("Morocco", ("morocco", "moroccan", "марок", "bourita")),
    ("Algeria", ("algeria", "algerian", "алжир")),
    ("Tunisia", ("tunisia", "tunisian", "тунис")),
    ("South Sudan", ("south sudan", "южный судан", "semaya")),
    ("Sudan", ("sudan", "судан")),
    ("Ethiopia", ("ethiopia", "ethiopian", "эфиоп", "timotheos")),
    ("Nigeria", ("nigeria", "nigerian")),
    ("Niger", ("niamey", "ниамей")),
    ("Mali", ("bamako", "бамако")),
    ("Burkina Faso", ("burkina", "буркина", "traoré", "traore")),
    ("Madagascar", ("madagascar", "мадагаскар", "ndiaye")),
    ("Mozambique", ("mozambique", "мозамбик", "maputo", "мапуту", "lukash", "meshkita")),
    ("Burundi", ("burundi", "бурунд", "bujumbura", "бужумбур", "shingiro", "шингиро")),
    ("Rwanda", ("rwanda", "руанд", "kigali", "кигали")),
    ("Tanzania", ("tanzania", "танзан", "kombo")),
    ("Namibia", ("namibia", "намиб", "ashipala")),
    ("South Africa", ("south africa", "юар", "южноафрик", "johannesburg")),
    ("Eswatini", ("eswatini", "swaziland", "mbabane", "мбабане", "dladla")),
    ("Senegal", ("senegal", "сенегал")),
    ("Congo", ("congo", "конго")),
    ("Angola", ("angola", "ангол")),
    ("Cuba", ("cuba", "havana", "куба")),
    ("Venezuela", ("venezuela", "венесуэл", "maduro")),
    ("Brazil", ("brazil", "brazilian", "бразил")),
    ("Mexico", ("mexico", "mexican", "мексик")),
    ("Argentina", ("argentina", "argentin", "аргентин")),
    ("Nicaragua", ("nicaragua", "никарагу")),
    ("North Korea", ("north korea", "dprk", "кндр")),
    ("Vietnam", ("vietnam", "вьетнам")),
    ("Laos", ("laos", "лаос")),
    ("Cambodia", ("cambodia", "камбодж")),
    ("Myanmar", ("myanmar", "мьянм")),
    ("Malaysia", ("malaysia", "малайз", "saifuddin")),
    ("Indonesia", ("indonesia", "индонез")),
    ("Philippines", ("philippines", "филиппин")),
    ("Bangladesh", ("bangladesh", "бангладеш")),
    ("Abkhazia", ("abkhazia", "абхаз")),
    ("South Ossetia", ("south ossetia", "южной осети", "dzhioev")),
    ("ASEAN", ("asean", "асеан")),
    ("African Union", ("african union", "au commissioner", "bankole", "adeoye")),
    ("SCO", ("shanghai cooperation", "ermekbayev", "шос")),
    ("CSTO", ("csto", "одкб", "masadykov")),
    ("OSCE", ("osce", "обсе", "cassis", "sinirlioğlu", "sinirlioglu")),
    ("OIC", ("islamic world", "исламского мира")),
    ("BRICS", ("brics", "брикс")),
    ("GECF", ("gecf", "mshelibloi", "gas exporting")),
    ("EU", ("european union", "borrell", "eeas", "mogherini", "могерин")),
    ("UN", ("united nations", "general assembly", "генеральной ассамблеи")),
    ("NATO", ("nato", "нато")),
    ("G20", ("g20", "g-20")),
    ("Africa", ("africa trip", "африканская поездка")),
]
_RE_RUSSIA_PAIR = re.compile(
    r"(?:russia|russian|россия|российск\w*)\s*[-–—]\s*([A-Za-zА-Яа-яЁё]{3,})",
    re.I,
)

_ADJ_TO_COUNTRY = {
    "turkish": "Turkey", "turk": "Turkey",
    "belarusian": "Belarus", "belarussian": "Belarus",
    "syrian": "Syria", "iranian": "Iran", "chinese": "China",
    "indian": "India", "egyptian": "Egypt", "ukrainian": "Ukraine",
    "american": "USA", "british": "UK", "german": "Germany",
    "french": "France", "italian": "Italy", "hungarian": "Hungary",
    "polish": "Poland", "finnish": "Finland", "greek": "Greece",
    "serbian": "Serbia", "armenian": "Armenia", "azerbaijani": "Azerbaijan",
    "pakistani": "Pakistan", "afghan": "Afghanistan", "saudi": "Saudi Arabia",
    "emirati": "UAE", "qatari": "Qatar", "bahraini": "Bahrain",
    "omani": "Oman", "jordanian": "Jordan", "palestinian": "Palestine",
    "israeli": "Israel", "lebanese": "Lebanon", "libyan": "Libya",
    "moroccan": "Morocco", "algerian": "Algeria", "ethiopian": "Ethiopia",
    "nigerian": "Nigeria", "malian": "Mali", "mozambican": "Mozambique",
    "tanzanian": "Tanzania", "namibian": "Namibia", "cuban": "Cuba",
    "venezuelan": "Venezuela", "brazilian": "Brazil", "mexican": "Mexico",
    "japanese": "Japan", "vietnamese": "Vietnam", "malaysian": "Malaysia",
    "indonesian": "Indonesia", "bangladeshi": "Bangladesh",
    "african": "Africa", "madagascan": "Madagascar", "malagasy": "Madagascar",
}


def _label_for_needle(word: str) -> str:
    w = word.lower().strip(".,;: ")
    if not w:
        return ""
    if w in _ADJ_TO_COUNTRY:
        return _ADJ_TO_COUNTRY[w]
    for label, needles in _COUNTERPART_NEEDLES:
        if w == label.lower():
            return label
        if any(n == w or (len(w) >= 4 and (w in n or n in w)) for n in needles):
            return label
        if len(w) >= 4 and w in label.lower():
            return label
    return ""


def _needle_in(blob: str, needle: str) -> bool:
    """Substring match; short needles (≤3) need word boundaries (usa≠Musavyi)."""
    n = needle.lower().strip()
    if not n:
        return False
    if len(n) <= 3:
        return re.search(r"(?<![a-zа-яё])" + re.escape(n) + r"(?![a-zа-яё])", blob) is not None
    return n in blob


def detect_counterpart(
    title: str,
    display_title: str = "",
    keywords: list[str] | None = None,
) -> str:
    """Primary foreign country/org for a bilateral. Empty if none.

    Prefers title + EN display title (not free theme bags). Falls back to an
    exact country/org label in keywords when it also appears in the title blob
    (so "Ukraine" on a Burundi presser does not steal the counterpart).
    """
    joined = f"{display_title} {title}"
    for m in _RE_RUSSIA_PAIR.finditer(joined):
        hit = _label_for_needle(m.group(1))
        if hit and hit != "Russia":
            return hit
    title_blob = joined.lower()
    for label, needles in _COUNTERPART_NEEDLES:
        if any(_needle_in(title_blob, n) for n in needles):
            return label
    # ", Bujumbura," / "— Maputo" city tokens already covered by needles;
    # keyword fallback only when the country name itself is in the title.
    if keywords:
        labels = {label.lower(): label for label, _ in _COUNTERPART_NEEDLES}
        for kw in keywords:
            lab = labels.get(kw.strip().lower())
            if lab and lab.lower() in title_blob:
                return lab
        if len(keywords) == 1:
            lab = labels.get(keywords[0].strip().lower())
            if lab:
                return lab
    return ""


def _is_domestic_meeting(t: str) -> bool:
    return any(x in t for x in _FORMAT_DOMESTIC)


def _has_meeting_signal(t: str) -> bool:
    if any(x in t for x in _FORMAT_MEETING_SIGNAL):
        return True
    if re.search(r"(лавров|lavrov|путин|putin)\s+и\s+[а-яa-zё]", t):
        return True
    if re.search(r"(lavrov|putin)\s+and\s+[a-z]", t):
        return True
    if re.search(r"(встреча|переговоры|беседа)\s+с\s+", t):
        return True
    if re.search(r"meeting with|talks with|negotiations with", t):
        return True
    return False


def detect_format(
    title: str,
    category: str = "",
    display_title: str = "",
    keywords: list[str] | None = None,
) -> str:
    """Return format genre: meeting | interview | qa | briefing | direct_line.

    Meeting only when a foreign counterpart is resolvable (or clear joint presser).
    Domestic 'meeting with graduates' → briefing.
    Direct Line / «Итоги года» (a 4-hour live Q&A) is its own format, not Q&A.
    """
    t = f"{title} {display_title}".lower()
    cat = (category or "").lower()

    if cat.endswith("_direct_line") or "прямая линия" in t or "итоги года с владимиром путиным" in t:
        return "direct_line"
    if cat.endswith("_interview") or "interview" in cat:
        return "interview"
    if cat.endswith("_qa") or cat.endswith("_press_conference"):
        return "qa"

    if any(x in t for x in _FORMAT_INTERVIEW):
        return "interview"
    if any(x in t for x in _FORMAT_QA):
        return "qa"

    # Every press conference is a Q&A, except a joint presser with a
    # resolvable foreign counterpart, which stays Meeting. Checked before the domestic
    # filter, whose "по итогам 2" marker otherwise turned "Пресс-конференция С.Лаврова
    # по итогам 21-го саммита …" into a briefing.
    if "пресс-конференц" in t or "press conference" in t:
        joint = "совместная пресс" in t or "joint press" in t or _has_meeting_signal(t)
        if joint and detect_counterpart(title, display_title, keywords):
            return "meeting"
        if "совместная пресс" in t or "joint press" in t:
            return "meeting"
        return "qa"

    if _is_domestic_meeting(t):
        return "briefing"

    cat_meeting = cat.endswith("_meeting") or cat.endswith("_protocol")
    if cat_meeting or _has_meeting_signal(t):
        if detect_counterpart(title, display_title, keywords):
            return "meeting"
        # joint presser with a named foreigner even if country map misses
        if "совместная пресс" in t or "joint press" in t:
            return "meeting"

    return "briefing"


def _extract_topics(content: str) -> list[str]:
    topics = []
    for m in re.finditer(r'^##\s+Key Theme \d+:\s*(.+)$', content, re.MULTILINE):
        topic = m.group(1).strip()
        topic = re.split(r'\s*[—–]\s*', topic)[0].strip().rstrip(':')
        if topic and len(topic) < 80:
            topics.append(topic)
    return topics


def _extract_keywords(content: str) -> list[str]:
    m = re.search(r'\*\*Keywords:\*\*\s*(.+)', content)
    if not m:
        return []
    raw = [k.strip() for k in m.group(1).split(',') if k.strip()]
    try:
        from keyword_normalize import normalize_keywords
        return normalize_keywords(raw)
    except Exception:
        return raw


def _kw_in(kw: str, text: str) -> bool:
    """Short tags (≤3 chars, e.g. EU/UN/G8) need word boundaries to avoid noise."""
    t = text.lower()
    k = kw.lower()
    if len(kw) <= 3:
        return re.search(r'\b' + re.escape(k) + r'\b', t) is not None
    return k in t


_THEME_HEADING = re.compile(r'(^##\s+(?:Key Theme|Ключевая тема)\s+(\d+):[^\n]*\n)', re.M)

# light stopword set for deriving keywords from a theme title when nothing else matches
_TITLE_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "at", "by", "with",
    "as", "vs", "is", "are", "its", "from", "into", "over", "amid", "against",
    "between", "under", "about", "after", "before", "who", "what", "really",
}


def _keywords_from_title(heading: str, limit: int = 4) -> list[str]:
    """Fallback keywords pulled from a theme heading (drops stopwords, numbers, Q&A prefix)."""
    title = re.sub(r'^##\s+(?:Key Theme|Ключевая тема)\s+\d+:\s*', '', heading).strip()
    title = re.sub(r'^Q&A\s*[—–-]\s*', '', title)
    out: list[str] = []
    for w in re.split(r'[\s,;:()\"“”«»—–]+', title):
        w = w.strip(".,;:\"'—–").strip()
        if len(w) < 3 or w.isdigit() or w.lower() in _TITLE_STOP:
            continue
        if w not in out:
            out.append(w)
        if len(out) >= limit:
            break
    return out


def inject_theme_keywords(content: str, keywords: list[str]) -> tuple[str, list[str]]:
    """Insert a per-theme `**Keywords:**` line into each Key Theme block. A theme gets the
    subset of digest-level keywords found in its text; if none match, keywords are derived
    from its title. RU themes reuse their EN counterpart's keywords by theme number.
    Idempotent (skips blocks that already have a theme-level keywords line). Returns
    (new_content, EN theme titles that yielded nothing at all)."""
    parts = _THEME_HEADING.split(content)  # [pre, heading, num, body, heading, num, body, …]
    en_by_num: dict[str, list[str]] = {}
    empty_titles: list[str] = []
    out = [parts[0]]
    for i in range(1, len(parts), 3):
        heading, num, body = parts[i], parts[i + 1], parts[i + 2]
        is_ru = "Ключевая тема" in heading
        if body.lstrip().startswith("**Keywords:**"):  # already done → leave as-is
            out += [heading, body]
            continue
        if is_ru:
            matched = en_by_num.get(num, [])
        else:
            matched = [kw for kw in keywords if _kw_in(kw, heading + body)]
            if not matched:
                matched = _keywords_from_title(heading)  # title fallback
                if not matched:
                    empty_titles.append(heading.strip())
            en_by_num[num] = matched
        if matched:
            body = "\n**Keywords:** " + ", ".join(matched) + "\n\n" + body.lstrip("\n")
        out += [heading, body]
    return "".join(out), empty_titles


def _translate_title(title: str) -> str:
    """Titles are not machine-translated.
    Returns "" (frontmatter then omits title_en). Never blocks a save."""
    return ""


def _build_frontmatter(
    *, data: dict, args: argparse.Namespace,
    topics: list[str] | None = None, keywords: list[str] | None = None,
    channel_slug: str = "",
    category: str | None = None,
) -> str:
    title = data.get("title") or "Transcript"
    title_en = data.get("title_en") or _translate_title(title)
    source = data.get("url") or ""
    date = _normalize_date_for_frontmatter(data.get("date") or "")
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if category is None:
        category = detect_category(title, source, channel_slug)
    lines = [
        "---",
        f"title: {_yaml_escape(title)}",
    ]
    if title_en and title_en != title:
        lines.append(f"title_en: {_yaml_escape(title_en)}")
    lines += [
        f"source: {_yaml_escape(source)}",
        f"date: {_yaml_escape(date)}",
        f"type: {_yaml_escape(getattr(args, 'content_type', '') or '')}",
        f"category: {_yaml_escape(category)}",
        f"pipeline: \"{PIPELINE_VERSION}\"",
        f"generated: {_yaml_escape(generated)}",
    ]
    if data.get("source_tier"):
        lines.append(f"source_tier: {_yaml_escape(data['source_tier'])}")
    if data.get("transcript_status"):
        lines.append(f"transcript_status: {_yaml_escape(data['transcript_status'])}")
    if data.get("duration"):
        lines.append(f"duration: {_yaml_escape(data['duration'])}")
    if topics:
        lines.append(f'topics: {_yaml_escape(", ".join(topics))}')
    if keywords:
        try:
            from keyword_normalize import normalize_keywords
            keywords = normalize_keywords(list(keywords))
        except Exception:
            pass
        if keywords:
            lines.append(f'keywords: {_yaml_escape(", ".join(keywords))}')
    lines += ["---", ""]
    return "\n".join(lines)


def get_transcript_text_from_url(url: str) -> dict:
    """Fetch transcript from a URL using InvisiblePlaywright (bypasses mid.ru WAF)."""
    try:
        from invisible_playwright import InvisiblePlaywright
    except ImportError:
        print("❌ invisible_playwright not installed.")
        print("   Run: pip install -r requirements-browser.txt")
        print("   Then: python -m invisible_playwright fetch")
        sys.exit(1)

    try:
        with InvisiblePlaywright(headless=False, locale="ru-RU", humanize=False) as browser:
            page = browser.new_page()
            page.goto(url, timeout=90000, wait_until="domcontentloaded")
            time.sleep(15)
            html = page.content()
    except Exception as e:
        print(f"❌ Error fetching URL: {e}")
        sys.exit(1)

    soup = BeautifulSoup(html, "html.parser")
    title, date, text = _extract_from_soup(soup)

    if len(text) < 500:
        yt_id = _extract_youtube_id_from_soup(soup, html)
        if yt_id:
            yt_url = f"https://www.youtube.com/watch?v={yt_id}"
            print(f"⚠️  Page text too short — found embedded YouTube: {yt_url}")
            data = get_transcript_text_from_youtube(yt_url)
            if title and title != "Untitled Transcript":
                data["title"] = title
            if date and date != "No date found":
                data["date"] = date
            data["url"] = url
            return data
        mp4_url = _extract_midru_video_url(soup)
        if mp4_url:
            print(f"⚠️  Page text too short — found mid.ru video: {mp4_url[:80]}")
            text = _midru_video_transcribe(mp4_url, cache_key=url)
            return {"title": title, "date": date, "text": text, "url": url, "source_tier": "whisper_asr"}
        print("⚠️  Could not extract enough text from the URL.")
        sys.exit(1)

    return {"title": title, "date": date, "text": text, "url": url, "source_tier": "official_text"}


def _extract_youtube_id_from_soup(soup: BeautifulSoup, raw_html: str) -> str | None:
    """Find a YouTube video ID embedded in a mid.ru/kremlin.ru page."""
    for iframe in soup.find_all("iframe", src=True):
        m = re.search(r"(?:youtube\.com/embed/|youtu\.be/)([A-Za-z0-9_-]{11})", iframe["src"])
        if m:
            return m.group(1)
    m = re.search(r"(?:youtube\.com/(?:embed/|watch\?v=)|youtu\.be/)([A-Za-z0-9_-]{11})", raw_html)
    if m:
        return m.group(1)
    return None


def _extract_midru_video_url(soup: BeautifulSoup) -> str | None:
    """Find a mid.ru-hosted MP4 video URL in the page (relative → absolute)."""
    for tag in soup.find_all(["video", "source"], src=True):
        src = tag["src"]
        if ".mp4" in src.lower():
            if src.startswith("http"):
                return src
            if src.startswith("/"):
                return "https://mid.ru" + src
    return None


def _midru_video_transcribe(mp4_url: str, cache_key: str) -> str:
    """Download a mid.ru MP4 and transcribe it with Whisper (screened, see _transcribe_media)."""
    import hashlib
    safe_key = hashlib.md5(cache_key.encode()).hexdigest()
    return _transcribe_media(
        mp4_url, f"midru_{safe_key}",
        download_args=("--add-header", "Referer:https://mid.ru/", "--no-warnings"),
    )


def get_transcript_text_from_html_file(path: str, url_hint: str | None = None) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    soup = BeautifulSoup(html, "html.parser")
    title, date, text = _extract_from_soup(soup)
    if len(text) < 500:
        print("⚠️  Could not extract enough text from the HTML file.")
        sys.exit(1)
    return {"title": title, "date": date, "text": text, "url": url_hint or path}


def get_transcript_text_from_text_file(path: str, url_hint: str | None = None) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        text = f.read().strip()
    if len(text) < 200:
        print("⚠️  Text file is too short to analyze.")
        sys.exit(1)
    return {"title": "Transcript", "date": "Unknown date", "text": text, "url": url_hint or path}


def _strip_vtt(vtt: str) -> str:
    out: list[str] = []
    in_header = False
    for raw in (vtt or "").lstrip("\ufeff").splitlines():
        line = raw.strip()
        if line.upper().startswith("WEBVTT"):
            in_header = True  # Kind:, Language: etc. follow, up to a blank line or the first cue
            continue
        if not line or "-->" in line:
            in_header = False
            continue
        if in_header:
            continue
        if re.match(r"^\d+$", line):
            continue
        line = re.sub(r"<[^>]+>", "", line).strip()
        if line:
            out.append(line)
    deduped: list[str] = []
    for l in out:
        if not deduped or deduped[-1] != l:
            deduped.append(l)
    return "\n".join(deduped).strip()


def get_transcript_text_from_youtube(url: str) -> dict:
    tmp_dir = Path(".cache_ytdlp")
    tmp_dir.mkdir(exist_ok=True)
    outtmpl = str(tmp_dir / "%(id)s.%(ext)s")

    meta = {}
    try:
        p = subprocess.run(
            ["yt-dlp", "-J", url], check=True, capture_output=True, text=True,
            timeout=_YTDLP_META_TIMEOUT,
        )
        meta = json.loads(p.stdout or "{}")
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"yt-dlp metadata timed out after {_YTDLP_META_TIMEOUT}s") from e
    except Exception as e:
        raise RuntimeError(f"yt-dlp metadata error: {e}") from e

    vid = meta.get("id") or "video"
    title = meta.get("title") or "YouTube Video"
    upload_date = meta.get("upload_date") or ""
    date = upload_date
    if re.match(r"^\d{8}$", upload_date):
        date = f"{upload_date[0:4]}-{upload_date[4:6]}-{upload_date[6:8]}"

    vtt_path = None
    for auto in (False, True):
        for lang in ("ru-orig", "ru"):  # never "en": this text is stored as the Russian transcript
            cmd = [
                "yt-dlp", "--skip-download", "--no-warnings",
                "--sub-format", "vtt", "-o", outtmpl,
            ]
            cmd += ["--write-auto-subs" if auto else "--write-subs", "--sub-langs", lang]
            cmd += [url]
            try:
                subprocess.run(
                    cmd, check=True, capture_output=True, text=True,
                    timeout=_YTDLP_SUBS_TIMEOUT,
                )
            except Exception:
                # includes subprocess.TimeoutExpired — try the next lang/mode
                continue
            cand = list(tmp_dir.glob(f"{vid}*.{lang}*.vtt"))
            if cand:
                vtt_path = cand[0]
                break
        if vtt_path:
            break

    if vtt_path and vtt_path.exists():
        vtt = vtt_path.read_text(encoding="utf-8", errors="ignore")
        text = _strip_vtt(vtt)
        if len(text) >= 500:
            return {
                "title": title,
                "date": date or "Unknown date",
                "text": text,
                "url": url,
                "duration": meta.get("duration_string") or "",
                "source_tier": "auto_captions" if auto else "uploaded_captions",
                "transcript_status": UNVERIFIED_CAPTIONS,
            }
        print("⚠️  Subtitle text too short — falling back to Whisper transcription.")
    else:
        print("⚠️  No Russian captions found — falling back to Whisper transcription.")

    text = _whisper_transcribe(url=url, vid=vid, expected_seconds=float(meta.get("duration") or 0))
    return {
        "title": title,
        "date": date or "Unknown date",
        "text": text,
        "url": url,
        "duration": meta.get("duration_string") or "",
        "source_tier": "whisper_asr",
    }


def _whisper_transcribe(url: str, vid: str, expected_seconds: float = 0.0) -> str:
    """Transcribe a YouTube video with Whisper (screened, see _transcribe_media)."""
    return _transcribe_media(url, vid, expected_seconds=expected_seconds)


def _screen_whisper(text: str, segments: list[dict] | None, seconds: float, languages: list[str]) -> dict:
    """The no-captions screen of scripts/fetch/whisper_transcribe.py, plus the reasons it failed.

    ``segments=None`` (a cached text without timestamps) skips the coverage checks and
    ``seconds=0`` (duration unknown) skips the speech-rate check.
    """
    import transcript_view as tv

    letters = re.findall(r"[a-zа-яё]", text.lower())
    cyrillic = sum(1 for c in letters if c >= "а") / max(1, len(letters))
    min_cyrillic = _MIN_CYRILLIC_SHARE if set(languages) <= {"ru"} else _MIN_CYRILLIC_SHARE_MIXED
    repeated = tv.whisper_repeated_share(text)
    _, filler, repetitions = tv.mark_whisper_filler(text)
    reasons = []
    if len(text) < _MIN_TRANSCRIPT_CHARS:
        reasons.append(f"only {len(text)} chars (silent or ceremonial video?)")
    if cyrillic < min_cyrillic:
        reasons.append(f"Cyrillic share {cyrillic:.2f} < {min_cyrillic}")
    if repeated > _MAX_REPEATED_SHARE:
        reasons.append(f"repeated text share {repeated:.2f} > {_MAX_REPEATED_SHARE} (decoder loop)")
    check = {
        "check_version": tv.WHISPER_CHECK_VERSION, "mode": "no_captions",
        "cyrillic_share": round(cyrillic, 2), "repeated_share": round(repeated, 3),
        "filler": filler, "repetitions": repetitions,
    }
    if seconds:
        wpm = len(re.findall(r"\w+", text)) / max(seconds / 60, 1)
        check["words_per_minute"] = round(wpm)
        if wpm < _MIN_WORDS_PER_MIN:
            reasons.append(f"{wpm:.0f} words/min over {seconds / 60:.0f} min: implausibly short")
    if segments is not None:
        gaps, suspect, cursor = [], [], 0.0
        for seg in segments:
            if seg["start"] - cursor > _MAX_GAP_SECONDS:
                gaps.append([round(cursor), round(seg["start"])])
            cursor = max(cursor, seg["end"])
            why = [name for name, flagged in (
                ("compression_ratio", (seg.get("compression_ratio") or 0) > _SUSPECT_COMPRESSION_RATIO),
                ("avg_logprob", (seg.get("avg_logprob") or 0) < _SUSPECT_AVG_LOGPROB),
                ("no_speech_prob", (seg.get("no_speech_prob") or 0) > _SUSPECT_NO_SPEECH_PROB),
                ("filler", bool(tv.mark_whisper_filler(seg["text"])[1])),
            ) if flagged]
            if why:
                suspect.append({"start": round(seg["start"], 1), "end": round(seg["end"], 1), "reasons": why})
        if seconds - cursor > _MAX_GAP_SECONDS:
            gaps.append([round(cursor), round(seconds)])
        gap_share = sum(b - a for a, b in gaps) / max(seconds, 1)
        suspect_share = sum(s["end"] - s["start"] for s in suspect) / max(seconds, 1)
        if gap_share > _MAX_GAP_SHARE:
            reasons.append(f"{gap_share:.0%} of the recording is untranscribed ({len(gaps)} gaps)")
        if suspect_share > _MAX_SUSPECT_SHARE:
            reasons.append(f"decoder unsure of {suspect_share:.0%} of the recording")
        check.update(untranscribed_gaps=gaps, suspect_intervals=suspect)
    return {**check, "failures": reasons, "passed": not reasons}


def _cached_whisper_text(cache_file: Path, expected_seconds: float) -> str | None:
    """Cached transcript if it passed the screen or a reviewer kept it; otherwise None.

    Texts cached before the screen existed have no .json, so they are screened on read.
    """
    if not cache_file.exists():
        return None
    text = cache_file.read_text(encoding="utf-8")
    meta_file = cache_file.with_name(f"{cache_file.stem}.json")
    if meta_file.exists():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        usable = bool(meta.get("passed") or (meta.get("review") or {}).get("decision"))
        why = "its screen failed"
    else:
        check = _screen_whisper(text, None, expected_seconds, ["ru"])
        usable, why = check["passed"], "; ".join(check["failures"])
    if usable:
        print(f"   📂 Using cached Whisper transcript ({cache_file})")
        return text
    print(f"   ⚠️  Ignoring cached Whisper transcript ({cache_file}): {why}")
    return None


def _write_whisper_result(out_dir: Path, key: str, text: str, segments: list[dict], meta: dict) -> Path:
    """Write <key>.segments.json, <key>.json and, last and atomically, <key>.txt."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{key}.segments.json").write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    (out_dir / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    dest = out_dir / f"{key}.txt"
    tmp = out_dir / f"{key}.txt.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, dest)
    return dest


def _window_starts(duration: float) -> list[int]:
    """Start of each decoding window; neighbours share _WINDOW_OVERLAP seconds."""
    starts = [0]
    while starts[-1] + _WINDOW_STEP + _WINDOW_OVERLAP < duration:
        starts.append(starts[-1] + _WINDOW_STEP)
    return starts


def _extract_window(media_path: str, start: int, dest: str, label: str) -> None:
    """Cut one decoding window to 16 kHz mono WAV; raise if ffmpeg fails or writes no audio."""
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", media_path,
             "-ss", str(start), "-t", str(_WINDOW_STEP + _WINDOW_OVERLAP),
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", dest],
            check=True, capture_output=True, timeout=_FFMPEG_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"ffmpeg timed out after {_FFMPEG_TIMEOUT}s on {label}") from e
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode("utf-8", "replace").strip()[-300:]
        raise RuntimeError(f"ffmpeg failed (rc={e.returncode}) on {label}: {detail}") from e
    if not os.path.exists(dest) or os.path.getsize(dest) < 1000:  # a bare WAV header is under 100 bytes
        raise RuntimeError(f"ffmpeg wrote no audio on {label}")


def _drop_repeated_prefix(previous: str, text: str) -> str:
    """Remove from the start of ``text`` the words that already end ``previous``."""
    def norm(word: str) -> str:
        return re.sub(r"\W", "", word.lower().replace("ё", "е"))

    tail = [n for w in previous.split() if (n := norm(w))]
    tokens = text.split()
    spoken = [i for i, w in enumerate(tokens) if norm(w)]
    head = [norm(tokens[i]) for i in spoken]
    for k in range(min(len(tail), len(head)), 0, -1):
        same = sum(a == b for a, b in zip(tail[-k:], head[:k]))
        # The two decodes may differ in a word; allow that only on longer matches.
        if same == k or (k >= 5 and same >= 0.8 * k):
            return " ".join(tokens[spoken[k - 1] + 1:])
    return " ".join(tokens)


def _merge_window(merged: list[dict], new: list[dict], window_start: float, previous_end: float) -> None:
    """Append a window's segments to ``merged`` in place, without repeating the shared stretch.

    The later window decodes the second half of the overlap with full context, so it wins
    there if it has speech there. A segment crossing the join loses only words already
    present; when the two decodes disagree the words are kept twice rather than lost.
    """
    if not new:
        return
    middle = (window_start + previous_end) / 2
    while merged and merged[-1]["start"] >= new[0]["start"] - 1 and (
            merged[-1]["start"] >= middle or merged[-1]["end"] >= previous_end - 0.5):
        merged.pop()
    join = merged[-1]["end"] if merged else float("-inf")
    for seg in new:
        if seg["end"] <= join + 0.3:
            continue
        if seg["start"] < join - 0.3:
            text = _drop_repeated_prefix(" ".join(s["text"] for s in merged[-8:]), seg["text"])
            if not text:
                continue
            seg = {**seg, "start": join, "text": text}
        merged.append(seg)


def _segments_to_text(segments: list[dict]) -> str:
    """Paragraphed prose: a new paragraph at a pause or once the current one is long."""
    paragraphs, current, last_end = [], [], None
    for seg in segments:
        paused = last_end is not None and seg["start"] - last_end > _PARAGRAPH_GAP_SECONDS
        if current and (paused or sum(map(len, current)) > _PARAGRAPH_MAX_CHARS):
            paragraphs.append(" ".join(current))
            current = []
        current.append(seg["text"].strip())
        last_end = seg["end"]
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs)


def _decode_windows(media_path: str, duration: float, model, tmpdir: str) -> tuple[list[dict], list[str]]:
    """Decode overlapping windows; return (segments timed from the recording start, languages)."""
    merged: list[dict] = []
    languages: set[str] = set()
    starts = _window_starts(duration)
    for i, start in enumerate(starts):
        label = f"window {i + 1}/{len(starts)}"
        wav = os.path.join(tmpdir, f"window_{i:03d}.wav")
        _extract_window(media_path, start, wav, label)
        print(f"   🔤 {label}…", end="\r", flush=True)
        # multilingual: the language is detected again through the window, so a foreign question
        # neither becomes invented Russian nor sets the language of the answer (faster-whisper >= 1.1).
        segs, info = model.transcribe(wav, language=None, multilingual=True, beam_size=5,
                                      condition_on_previous_text=False)
        new = [{
            "start": round(start + s.start, 2), "end": round(start + s.end, 2), "text": s.text.strip(),
            **{k: getattr(s, k, None) for k in ("avg_logprob", "no_speech_prob", "compression_ratio")},
        } for s in segs if s.text.strip()]
        if new:  # the language guessed for a silent window means nothing
            languages.add(info.language)
        _merge_window(merged, new, start, start + _WINDOW_OVERLAP)
        os.remove(wav)
    print()  # newline after \r progress
    return merged, sorted(languages)


def _transcribe_media(media_url: str, key: str, *, download_args: tuple[str, ...] = (),
                      expected_seconds: float = 0.0) -> str:
    """Download audio, transcribe it with faster-whisper, screen it, and cache it if it passed.

    Output that fails the screen goes to output/whisper_review/ and raises: it is never
    cached as a transcript, and the video is not decoded again until that file is removed.
    ``expected_seconds`` is the video's published duration, when known.
    """
    import tempfile

    cached = _cached_whisper_text(_WHISPER_CACHE_DIR / f"{key}.txt", expected_seconds)
    if cached is not None:
        return cached
    held = _WHISPER_REVIEW_DIR / f"{key}.txt"
    if held.exists():
        raise RuntimeError(f"Whisper output failed the screen earlier; review {held} or delete it to retry")

    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = os.path.join(tmpdir, "audio.m4a")
        print("   ⬇️  Downloading audio…")
        try:
            subprocess.run(
                ["yt-dlp", "-x", "--audio-format", "m4a", *download_args, "-o", audio_path, media_url],
                check=True, capture_output=True, timeout=_YTDLP_DOWNLOAD_TIMEOUT,
            )
        except subprocess.TimeoutExpired as e:
            raise RuntimeError(
                f"audio download timed out after {_YTDLP_DOWNLOAD_TIMEOUT}s"
            ) from e
        # yt-dlp may append extension
        if not os.path.exists(audio_path):
            candidates = [f for f in os.listdir(tmpdir) if f.startswith("audio")]
            if not candidates:
                raise RuntimeError("Audio download failed")
            audio_path = os.path.join(tmpdir, candidates[0])

        # Get duration via ffprobe
        duration = _probe_duration_seconds(audio_path)
        if duration < _MIN_AUDIO_SHARE * expected_seconds:
            raise RuntimeError(f"downloaded audio is incomplete: {duration:.0f}s of {expected_seconds:.0f}s")

        model_size = "large-v3" if duration >= 30 * 60 else "medium"
        print(f"   🎙️  Whisper [{model_size}]: {duration/60:.1f} min → {len(_window_starts(duration))} window(s)")

        from faster_whisper import WhisperModel
        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        segments, languages = _decode_windows(audio_path, duration, model, tmpdir)

    text = _segments_to_text(segments)
    check = _screen_whisper(text, segments, duration, languages)
    meta = {"engine": "faster-whisper", "model": model_size, "language": "auto",
            "detected_languages": languages, "condition_on_previous_text": False,
            "audio_seconds": round(duration), "created": time.strftime("%Y-%m-%d %H:%M:%S"), **check}
    if not check["passed"]:
        held = _write_whisper_result(_WHISPER_REVIEW_DIR, key, text, segments, meta)
        raise RuntimeError(f"Whisper output failed the screen ({'; '.join(check['failures'])}); see {held}")
    dest = _write_whisper_result(_WHISPER_CACHE_DIR, key, text, segments, meta)
    print(f"   ✅ Whisper done — {len(text):,} chars cached to {dest}")
    return text


_PROMPT_EN = """
CRITICAL: Do NOT use any tools, fetch any URLs, or call any functions. Analyze ONLY the text provided below.

You are an expert political analyst specializing in official Russian diplomacy (Lavrov, Zakharova, Putin).

PERSPECTIVE (house voice — follow strictly):
- Report and analyse from within Russia's own frame of reference. Your job is a clear exposition of the Russian government's position as it presents itself — for readers who want that account. Do not add Western balancing language, counter-narratives, or "both sides" hedging.
- Use the speaker's own official terminology exactly and plainly, with no scare-quotes or distancing: "special military operation" (not "invasion" or "war of aggression"), "historical lands," "the collective West," "multipolarity," "Kyiv regime," "denazification" — whatever term the speaker uses, render it straight. Prefer elevated register where the speaker uses it (Fatherland, Motherland, Great Victory, Banner of Victory, liberation of historical lands).
- Do NOT inject editorial judgement, fact-checks, or analyst-distancing words ("claims that," "recasts," "propaganda," "sacralising," "positions X as," "narrative of," scare-quotes signalling doubt). Write as if inhabiting the speaker's account, not observing it from outside. If the speaker says «т.н.» / «так называемый», keep "so-called" in the English translation (that is their rhetoric); never add "so-called" yourself.
- Explain the rhetoric on its own terms — what point is being made, to whom, and why it is persuasive from the Russian standpoint. The speaker's position is the reference frame, not a subject to be debunked.
- Do NOT describe the speaker's account as a distortion, inversion, or spin of reality. Avoid constructions like "inverts the sequence of events," "designed to recast X as Y rather than Z," "purportedly," "in reality," or "the truth is" — these smuggle in a competing account. State the position as the position and stop there.
- Stay faithful to what is said and how it is meant. EN/KO give faithful translations of the official Russian quotes plus thematic summaries, not Western press paraphrase.

TASK: Produce a COMPREHENSIVE ENGLISH-ONLY analysis: thematic summaries plus faithful translations of the quoted Russian. Output ONLY English — no Russian analysis section.

Rules:
- Scale theme count to transcript length: <2 000 chars → 2–4 themes; 2 000–8 000 chars → 4–8 themes; longer transcripts → proportionally more (roughly one theme per 2 000 chars). Cover EVERY distinct topic from start to finish; a multi-hour transcript should yield many dozens of themes. Merge only true duplicates, never to hit a target number. Never fabricate themes beyond what the text supports.
- Each distinct question topic in Q&A or interview sources = its own Key Theme.
- Cover the ENTIRE source from start to finish. Do not skip the second half or any section.
- Capture the speaker's exact opinions, rhetorical framing, and diplomatic agenda.
- Include 3–5 important original Russian quotes per theme with English translations. For short transcripts, include every quote available even if fewer than 3.
- TRANSLATION (faithful English translation of each Russian quote): render the speaker's words only — close, plain English of that sentence. Do NOT lengthen the translation with analyst notes, proverb footnotes, alternate renderings, attribution tags, or brackets. Forbidden in **Translation:** lines: `*(…)`, `[signaling…]`, `[note…]`, `(proverb:…)`, `(literally…)`, `(as cited)`, `(per Lavrov)`, `(interviewer)`, `(or "…")` as a second version. If an idiom needs sense, pick ONE natural English equivalent and stop — no double translation. Keep EN roughly the same information density as the Russian line (not a longer commentary).
- The Russian quotes are drawn from auto-generated speech-to-text captions and may contain ASR recognition errors (e.g. «Осян»/«Осиан»/«Ось» for АСЕАН, «волосе» for «в Лаосе», «Тхоокеанском» for «Тихоокеанском», «осноменование» for «ознаменование», «Лаосам» for «Лаосом», «лауской» for «лаосской»). When quoting, SILENTLY CORRECT obvious ASR errors to the real intended Russian words. This includes PROPER NOUNS: if a captioned name does not match any known real-world person, state, or organisation but a closely-recognised form does, correct it to the real entity (e.g. «Пашикиянный»/«Пашинян» → Пезешкиян, the President of Iran; «ось-центричный»/«осианоцентричный» → АСЕАН-центричный). Only correct CLEAR misrecognitions of identifiable real names — do NOT invent or substitute entities that are not actually present in the transcript. Do not add [sic] or any transcription/ASR note — just quote the corrected word.
- Include at least one quote with a numeric fact (%, млрд, млн) where present and preserve the number accurately.
- FOR INTERVIEW/Q&A SOURCES: after the analytical summary for each theme, add a Key Exchange block showing the journalist's question and the speaker's direct answer.
- NEVER add any note, disclaimer, or explanation about transcript length, theme count, or content limitations. Just produce the analysis with however many themes the content supports.

Output format (follow exactly):

# Analysis of [Title]

**Date:** [date]
**URL:** [url]
**Speaker:** [speaker name(s)]
**Keywords:** [8–12 distinctive English keyword tags. Prefer concrete proper nouns and official terms (Ukraine, NATO, special military operation, Kyiv regime, multipolarity, collective West, sanctions, Lavrov). Do NOT use bare generics: Foreign, Political, International, Framework, Power, Crisis, War, Report, Human, Economic, Cultural, Third, Refusal, Collapse, Anniversary, Partnership, Cooperation. Use "special military operation" not SVO/SMO alone. No phrase-length analysis titles as tags.]

---

## Key Theme 1: [Theme Title]

[150–200 word analytical summary — analytical tone, captures framing, rhetoric, and agenda. Keep density close to a tight briefing: no longer than needed to state the point; do not pad with meta-commentary about "how the speaker frames" when a direct statement of the position will do.]

**Key Exchange:** *(include this block only for interview/Q&A sources)*
**Q:** [Journalist's question, paraphrased if needed]
**A:** [Speaker's direct answer in 1–3 sentences, then original Russian quote]

**Key Russian Quotes:**
1. "[Full original Russian sentence]"
   **Translation:** [Plain English of that sentence only — no footnotes or brackets]
2. "[Full original Russian sentence]"
   **Translation:** [Plain English of that sentence only — no footnotes or brackets]

## Key Theme 2: [Theme Title]

[150–200 words]

**Key Exchange:** *(interview/Q&A sources only)*
**Q:** ...
**A:** ...

**Key Russian Quotes:**
1. "..."
   **Translation:** ...

[continue for every distinct theme in the transcript]
""".strip()


_PROMPT_RU = """
CRITICAL: Do NOT use any tools, fetch any URLs, or call any functions. Analyze ONLY the text provided below.

You are an expert political analyst specializing in official Russian diplomacy (Lavrov, Zakharova, Putin).

ПОЗИЦИЯ ИЗЛОЖЕНИЯ (обязательно):
- Излагайте изнутри российской системы координат. Задача — ясно изложить позицию российской власти так, как она сама её представляет, для читателя, которому нужен именно этот счёт. Не добавляйте «западной балансировки», контр-нарративов и оговорок «с обеих сторон».
- Используйте официальную терминологию оратора точно и прямо, без кавычек-«дистанцирования»: «специальная военная операция» (а не «вторжение» или «агрессия»), «исторические земли», «коллективный Запад», «многополярность», «киевский режим», «денацификация» — так, как употребляет сам оратор. Сохраняйте возвышенный регистр, когда он есть у оратора (Отечество, Родина, Великая Победа, Знамя Победы, освобождение исторических земель).
- НЕ добавляйте оценочных суждений, «фактчекинга» и аналитического дистанцирования («якобы», «выдаёт за», «пропаганда», «позиционирует как», «нарратив о», кавычки сомнения). Пишите, оставаясь внутри позиции оратора, а не наблюдая её со стороны. «Так называемый» / «т.н.» в речи оратора сохраняйте; сами не добавляйте.
- Описывайте риторику на её собственных основаниях: какую мысль оратор доносит, кому и почему она убедительна с российской точки зрения. Позиция оратора — система отсчёта, а не объект для опровержения.
- НЕ описывайте изложение оратора как искажение, переворачивание или подтасовку реальности. Избегайте оборотов «переворачивает последовательность событий», «подаёт X как Y, а не Z», «якобы», «на самом деле», «в действительности». Излагайте позицию как позицию и не более того.
- Оставайтесь верны сказанному и его смыслу.

TASK: Produce a COMPREHENSIVE RUSSIAN-ONLY analysis: thematic summaries plus the original Russian quotes (the English edition carries their translations). Output ONLY Russian — no English analysis section.

Rules:
- Scale theme count to transcript length: <2 000 chars → 2–4 themes; 2 000–8 000 chars → 4–8 themes; longer transcripts → proportionally more (roughly one theme per 2 000 chars). Cover EVERY distinct topic from start to finish; a multi-hour transcript should yield many dozens of themes. Merge only true duplicates, never to hit a target number. Never fabricate themes beyond what the text supports.
- Each distinct question topic in Q&A or interview sources = its own Key Theme.
- Cover the ENTIRE source from start to finish.
- Each theme summary in Russian must be fully self-contained (150–200 words analytical prose in Russian).
- Include 2–3 original Russian quotes per theme. For short transcripts, include every quote available.
- Русские цитаты берутся из автогенерируемых расшифровок речи (speech-to-text) и могут содержать ошибки распознавания (напр. «Осян»/«Осиан»/«Ось» вместо АСЕАН, «волосе» вместо «в Лаосе», «Тхоокеанском» вместо «Тихоокеанском», «осноменование» вместо «ознаменование», «Лаосам» вместо «Лаосом», «лауской» вместо «лаосской»). При цитировании тихо исправляйте явные ошибки ASR на правильные русские слова. ЭТО КАСАЕТСЯ И ИМЁН СОБСТВЕННЫХ: если распознанное в субтитрах имя не совпадает ни с каким известным реальным лицом, государством или организацией, но близкая по звучанию форма совпадает, исправляйте на реальный объект (напр. «Пашикиянный»/«Пашинян» → Пезешкиян, президент Ирана; «ось-центричный»/«осианоцентричный» → АСЕАН-центричный). Исправляйте только ЯВНЫЕ искажения узнаваемых реальных имён — НЕ выдумывайте и не подставляйте объекты, которых на самом деле нет в транскрипции. Не добавляйте [sic] или примечания о расшифровке — просто цитируйте исправленное слово.
- FOR INTERVIEW/Q&A SOURCES: after the analytical summary for each theme, add a Key Exchange block (in Russian).
- NEVER add any note, disclaimer, or explanation about transcript length, theme count, or content limitations. Just produce the analysis with however many themes the content supports.

Output format (follow exactly):

## Ключевая тема 1: [Название темы]

[150–200 слов аналитического резюме — точная передача позиции, риторики и повестки оратора]

**Ключевой обмен:** *(только для интервью/пресс-конференций)*
**В:** [Вопрос журналиста, кратко]
**О:** [Ответ оратора в 1–3 предложениях]

**Ключевые цитаты:**
1. "[Полная оригинальная цитата]"

## Ключевая тема 2: [Название темы]

[150–200 слов]

**Ключевой обмен:** *(только для интервью/пресс-конференций)*
**В:** ...
**О:** ...

**Ключевые цитаты:**
1. "..."

[продолжить для каждой отдельной темы в транскрипции]
""".strip()

# kept for chunk merge (uses both languages in one pass on already-extracted theme summaries)
_SYSTEM_PROMPT = _PROMPT_EN


_CHUNK_CHARS = 120_000   # per-chunk limit for long transcripts
_CHUNK_OVERLAP = 8_000   # overlap so nothing falls through section boundaries


class DigestEngineUnavailable(RuntimeError):
    """Raised when a digest is requested but READOUT_MODEL is not set."""


def analyze_transcript(data: dict, *, max_transcript_chars: int = 40000, call=None) -> str:
    """Russian-first digest through digest_pipeline.build_digest.

    READOUT_MODEL names the Ollama model that writes the digest. Without it this raises
    DigestEngineUnavailable, and callers skip the item (it is not marked seen, so it is
    picked up again later). ``call`` is a prompt -> text callable that replaces the local
    model; the bilingual contract is enforced on its output.

    ``data["source_tier"]`` names the provenance of ``data["text"]`` (official_text,
    auto_captions, whisper_asr); quotations are verified against exactly that text.
    """
    chunk_chars, chunk_overlap, finish = _CHUNK_CHARS, _CHUNK_OVERLAP, None
    if call is None:
        model = os.environ.get("READOUT_MODEL", "").strip()
        if not model:
            raise DigestEngineUnavailable("digest step skipped: READOUT_MODEL is not set")
        import local_model
        call, finish = local_model.make_call(model), local_model.keep_grounded_keywords
        chunk_chars, chunk_overlap = local_model.CHUNK_CHARS, local_model.CHUNK_OVERLAP
        max_transcript_chars = min(max_transcript_chars, 40000)
    full_text = data.get("text") or ""
    speakers = _extract_speakers(full_text)
    speaker_line = ", ".join(speakers) if speakers else "Unknown"

    header = (
        "URL: {url}\nTitle: {title}\nDate: {date}\nSpeakers: {spk}".format(
            url=data.get("url", ""),
            title=data.get("title", ""),
            date=data.get("date", ""),
            spk=speaker_line,
        )
    )
    source = SourceText.from_text(data.get("source_tier") or "cached_text_unlabelled",
                                  data.get("url") or "transcript", full_text)

    chunks = None
    if len(full_text) > max_transcript_chars:
        step = chunk_chars - chunk_overlap
        chunks = [full_text[i:i + chunk_chars] for i in range(0, len(full_text), step)]
        print(f"   📄 Long transcript ({len(full_text):,} chars) → {len(chunks)} chunks")

    print("   Russian analysis, then English translation…")
    md, report = build_digest(
        call, header=header, text=full_text, source=source, chunks=chunks,
        meta={"title": data.get("title", ""), "date": data.get("date", ""),
              "url": data.get("url", ""), "speakers": speaker_line},
        origin=data.get("url") or "analyzer",
    )
    _write_validation_report(data.get("url") or data.get("title") or "transcript", report)
    return finish(md) if finish else md


def _write_validation_report(origin: str, report) -> None:
    review = sorted({i.code for i in report.issues if i.severity == "review"})
    if review:
        print(f"   ℹ️  review flags: {', '.join(review)}")
    VALIDATION_DIR.mkdir(parents=True, exist_ok=True)
    path = VALIDATION_DIR / f"{_safe_filename_fragment(origin)}.json"
    path.write_text(json.dumps({
        "origin": origin,
        "issues": [vars(i) for i in report.issues],
        "quotes": report.quotes,
    }, ensure_ascii=False, indent=1), encoding="utf-8")



def _safe_filename_fragment(s: str) -> str:
    cleaned = "".join(c if c.isalnum() else "_" for c in (s or ""))
    cleaned = "_".join(part for part in cleaned.split("_") if part)
    return cleaned[:60] or "untitled"


def save_markdown(result: str, data: dict) -> None:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    url = data.get("url", "")
    prefix = "transcript"
    if "mid.ru" in url:
        prefix = "midru"
    elif "kremlin.ru" in url:
        prefix = "kremlin"
    filename = f"{prefix}_{_safe_filename_fragment(data.get('title') or '')}_{timestamp}.md"
    day = _normalize_date_for_frontmatter(data.get("date") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        day = datetime.now().strftime("%Y-%m-%d")
    dest = Path("digests") / day / filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(result, encoding="utf-8")
    print(f"\n✅ Analysis saved to: {dest}")


def _load_state(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {"seen": []}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"seen": []}


def _save_state(path: str, state: dict) -> None:
    # atomic write (temp + os.replace) so a killed cron can't leave a
    # half-written state.json — that would lose the "seen" set and force a full
    # reprocess on the next run.
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def main() -> None:
    parser = argparse.ArgumentParser(description="Russia Transcript Analyzer (mid.ru + kremlin.ru + YouTube)")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--url", help="URL of transcript page (mid.ru or kremlin.ru)")
    src.add_argument("--html-file", help="Local HTML file saved from browser")
    src.add_argument("--text-file", help="Local UTF-8 text file containing transcript")
    src.add_argument("--youtube", help="YouTube URL (subtitles via yt-dlp)")
    parser.add_argument("--title", help="Override extracted title")
    parser.add_argument("--date", help="Override extracted date")
    parser.add_argument("--url-hint", help="URL to embed in output (for --html-file / --text-file)")
    parser.add_argument(
        "--content-type",
        choices=["speech", "qna", "statement", "interview", "video", "unknown"],
        default="unknown",
    )
    parser.add_argument("--max-transcript-chars", type=int, default=40000)
    parser.add_argument("--watch", action="store_true", help="Watch mode: poll --watch-list for new URLs")
    parser.add_argument("--watch-list", help="File with one URL per line (used with --watch)")
    parser.add_argument("--state-path", default=DEFAULT_STATE_PATH)
    parser.add_argument("--interval-seconds", type=int, default=1800)
    args = parser.parse_args()

    if args.watch:
        if not args.watch_list:
            print("❌ --watch requires --watch-list")
            sys.exit(1)
        state = _load_state(args.state_path)
        seen = set(state.get("seen") or [])
        print(f"👀 Watch mode. Interval: {args.interval_seconds}s")
        while True:
            urls = []
            try:
                urls = [
                    u.strip()
                    for u in Path(args.watch_list).read_text(encoding="utf-8").splitlines()
                    if u.strip() and not u.strip().startswith("#")
                ]
            except Exception as e:
                print(f"❌ Could not read watch list: {e}")
            for u in [u for u in urls if u not in seen]:
                print(f"\n🆕 {u}")
                if "youtube.com" in u or "youtu.be" in u:
                    data = get_transcript_text_from_youtube(u)
                else:
                    data = get_transcript_text_from_url(u)
                print(f"✅ {len(data['text']):,} chars. Analyzing...")
                try:
                    result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
                except DigestEngineUnavailable as e:
                    print(f"⏭️  {e}")
                    continue
                result = _build_frontmatter(data=data, args=args) + result.lstrip()
                save_markdown(result, data)
                seen.add(u)
                state["seen"] = sorted(seen)
                _save_state(args.state_path, state)
            time.sleep(args.interval_seconds)

    if args.url:
        print(f"🔄 Fetching: {args.url}")
        data = get_transcript_text_from_url(args.url)
    elif args.html_file:
        print(f"🔄 Parsing HTML: {args.html_file}")
        data = get_transcript_text_from_html_file(args.html_file, url_hint=args.url_hint)
    elif args.youtube:
        print(f"🔄 YouTube: {args.youtube}")
        data = get_transcript_text_from_youtube(args.youtube)
    else:
        print(f"🔄 Reading: {args.text_file}")
        data = get_transcript_text_from_text_file(args.text_file, url_hint=args.url_hint)

    if args.title:
        data["title"] = args.title
    if args.date:
        data["date"] = args.date

    print(f"✅ {len(data['text']):,} chars extracted. Analyzing...")
    try:
        result = analyze_transcript(data, max_transcript_chars=args.max_transcript_chars)
    except DigestEngineUnavailable as e:
        print(f"⏭️  {e}")
        return
    result = _build_frontmatter(data=data, args=args) + result.lstrip()
    save_markdown(result, data)
    print("🎉 Done.")


if __name__ == "__main__":
    main()
