#!/usr/bin/env python3
"""Self-check: Kremlin YouTube titles must classify as putin_* with channel_slug='kremlin'.

Run: python3 test_putin_categorize.py

Guards the channel-aware detect_category fix — without slug='kremlin' these titles
contain no 'Путин' and would fall through to 'other' (skipped by discover.py).
"""
from analyzer import detect_category

CASES = [
    # (title, expected_category)
    ("Ответы на вопросы журналистов", "putin_qa"),
    ("Интервью Павлу Зарубину", "putin_interview"),
    ("Беседа с Премьер-министром Камбоджи Хун Манетом", "putin_briefing"),  # bilateral kept (diplomatic signaling)
    ("Заявления для прессы по итогам саммита Россия – АСЕАН", "putin_briefing"),
    ("Выступление на пленарном заседании ПМЭФ", "putin_briefing"),
    ("Прямая линия с Владимиром Путиным", "putin_direct_line"),
]

def main() -> None:
    fails = 0
    for title, expected in CASES:
        got = detect_category(title, "https://www.youtube.com/watch?v=x", channel_slug="kremlin")
        ok = got == expected
        print(f"  {'✅' if ok else '❌'}  {expected:20s} ← {title[:50]}  (got {got})")
        if not ok:
            fails += 1
    # Negative: without the slug hint, a nameless Kremlin title should fall to 'other'.
    got_nohint = detect_category("Беседа с Премьер-министром Камбоджи", "", channel_slug="")
    if got_nohint != "other":
        print(f"  ❌  no-slug hint broken: expected other, got {got_nohint}"); fails += 1
    else:
        print(f"  ✅  no-slug → other (confirms the hint is what makes Kremlin work)")
    # Lavrov/Zakharova on the kremlin channel still take priority over the kremlin hint.
    got_lavrov = detect_category("Ответы С.В.Лаврова на вопросы СМИ", "", channel_slug="kremlin")
    if got_lavrov != "lavrov_qa":
        print(f"  ❌  Lavrov priority broken on kremlin slug: got {got_lavrov}"); fails += 1
    else:
        print(f"  ✅  Lavrov named on kremlin channel → lavrov_qa (explicit name wins)")
    # Ceremony skip still fires on kremlin channel.
    got_ceremony = detect_category("Возложение венка к Вечному огню", "", channel_slug="kremlin")
    if got_ceremony != "other":
        print(f"  ❌  ceremony skip broken: got {got_ceremony}"); fails += 1
    else:
        print(f"  ✅  wreath-laying on kremlin channel → other (skipped)")
    # Bilateral meeting openers are KEPT as putin_briefing (scope knob off by default).
    for meeting in ("Беседа с Премьер-министром Камбоджи Хун Манетом",
                     "Встреча с Председателем КНР Си Цзиньпином"):
        gm = detect_category(meeting, "", channel_slug="kremlin")
        if gm != "putin_briefing":
            print(f"  ❌  meeting-keep broken: {meeting[:40]} → {gm}"); fails += 1
        else:
            print(f"  ✅  bilateral meeting kept → putin_briefing: {meeting[:40]}")
    for press in ("Заявления для прессы по итогам саммита Россия – АСЕАН",
                  "Выступление на пленарном заседании ПМЭФ"):
        gp = detect_category(press, "", channel_slug="kremlin")
        if gp != "putin_briefing":
            print(f"  ❌  press-facing broken: {press[:40]} → {gp}"); fails += 1
        else:
            print(f"  ✅  press-facing kept → putin_briefing: {press[:40]}")
    print("\nPASS" if fails == 0 else f"\nFAIL ({fails})")
    raise SystemExit(1 if fails else 0)


if __name__ == "__main__":
    main()