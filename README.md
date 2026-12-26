# readoutrussia: What Russian Officials Said, in Russian and English

readoutrussia turns official Russian speeches, briefings, and interviews into summaries by theme, with each quotation in Russian beside its English translation.

**[Open the site](https://readoutrussia.russkysong.com/)** · [Topics](https://readoutrussia.russkysong.com/topics/) · [Contact](mailto:admin@russkysong.com)

[![The readoutrussia home page: a dated list of statements beside the most frequent topics and the latest from each speaker](docs/images/home.png)](https://readoutrussia.russkysong.com/)

**On this page:** [What it does](#1-what-readoutrussia-does) · [Agenda](#2-the-agenda-it-follows) · [Method](#3-the-method-step-by-step) · [AI](#4-how-ai-is-used) · [Example](#5-one-speech-start-to-finish) · [Limits](#6-what-a-summary-can-and-cannot-show) · [Reuse](#7-reuse-and-contact)

## 1. What readoutrussia does

News reports usually carry one or two lines from a long Russian press conference. The full text is often available only in Russian. readoutrussia covers the whole event: what was raised, theme by theme, and in which words.

| On the site | What it gives you |
|---|---|
| **Summary** | Every theme of one speech or briefing, in Russian and English, with quotations and a link to the source |
| **Full transcript** | The saved text of the event, on 649 of the 777 summaries |
| **Topic page** | What officials have said on one subject over the years, newest first |
| **Search and filters** | Statements by speaker, title, and topic |

The Russian text is primary. The English is there to help you read it.

## 2. The agenda it follows

The collection holds 777 statements, from August 2009 to December 2026. The figures on this page are from December 2026.

**The question.** How does the Russian state explain its own policy, and how does that account change from year to year? The collection follows the people who speak for foreign policy, and keeps their words in the original so that they can be compared.

**Who speaks**

| Speaker | Office | Statements |
|---|---|---:|
| Sergey Lavrov | Foreign minister | 504 |
| Vladimir Putin | President | 167 |
| Dmitry Medvedev | President until 2012, then prime minister until 2020 | 48 |
| Maria Zakharova | Foreign ministry spokeswoman | 43 |
| Mikhail Mishustin | Prime minister | 5 |
| Elvira Nabiullina | Governor of the Bank of Russia | 3 |
| Ceremonies and joint events | | 7 |

**What they speak about.** Nine subjects have their own page. The count is the number of themes gathered from the summaries.

| Theme | Entries | Country or region | Entries |
|---|---:|---|---:|
| [Nuclear weapons and arms control](https://readoutrussia.russkysong.com/topics/nuclear/) | 438 | [Russia and China](https://readoutrussia.russkysong.com/topics/china/) | 361 |
| [Sanctions](https://readoutrussia.russkysong.com/topics/sanctions/) | 405 | [Russia and Africa](https://readoutrussia.russkysong.com/topics/africa/) | 277 |
| [Historical memory and the Second World War](https://readoutrussia.russkysong.com/topics/memory/) | 305 | [Russia and India](https://readoutrussia.russkysong.com/topics/india/) | 109 |
| [Religion, the Church and traditional values](https://readoutrussia.russkysong.com/topics/religion/) | 189 | | |
| [The Arctic](https://readoutrussia.russkysong.com/topics/arctic/) | 114 | | |
| [Artificial intelligence](https://readoutrussia.russkysong.com/topics/ai/) | 107 | | |

**What kind of event.** Briefings and speeches (315), question-and-answer sessions (156), meetings (156), interviews (138), and Putin's annual call-in programme (12).

## 3. The method, step by step

### Step 1. Find the statement

Most statements come from official YouTube channels, above all those of the foreign ministry and the Kremlin (619). Another 146 come from the ministry's website and 10 from the Kremlin's. Short clips are left out: a video normally needs to run for 15 minutes or have a transcript of at least 8,000 characters. Bilateral talks are kept at any length.

### Step 2. Get the Russian text

A summary needs a written text to work from: an official transcript, the video's captions, or a transcript made by speech recognition. The text is saved, so quotations can be checked against it later. For about two thirds of the collection (522 statements), the main text for that check comes from speech recognition.

### Step 3. Write the Russian summary first

Steps 3 and 5 describe the current method, used for 142 of the 777 summaries. The rest were written with earlier versions of it. The quotation check in step 4 covers old and new alike.

A language model divides the text into themes and summarizes each in Russian. It must copy quotations exactly, as unbroken passages, and may not join separate passages or mark a cut with dots.

### Step 4. Check every quotation

A program, not a language model, looks for each quotation in the saved Russian text. The whole passage must be there, in one piece. Where the saved text comes from captions or speech recognition, small spelling differences are allowed. Missing words, changed numbers, and changed negations are not. Quotations shorter than 12 letters are too short to check.

A quotation that fails is corrected from the source or removed. The check runs again on the whole collection each time the site is built, and one unsupported quotation stops the build. The rules are in [`quote_support.py`](quote_support.py) and [`verify_quotes.py`](verify_quotes.py).

### Step 5. Translate into English

The English is translated from the checked Russian summary, theme by theme, so both languages cover the same points in the same order. The Russian quotations are carried over unchanged.

### Step 6. Gather statements by topic

Each topic page has a written list of terms, such as [`topics/sanctions.yaml`](topics/sanctions.yaml). A theme joins the page when its heading matches. A passing mention inside another theme is left out. Nothing is rewritten: the page regroups quotations that are already in the summaries.

The "most frequent topics" list on the home page counts keywords over the 90 days before the newest statement. An arrow marks a topic that appeared at least half as often again as in the 90 days before that.

## 4. How AI is used

AI writes the summaries and the translations. Fixed rules check the quotations and build the topic pages.

| Task | Done by |
|---|---|
| Speech to text, where no official text is used | Speech recognition or YouTube's automatic captions |
| Dividing a speech into themes, and the summaries | Language model |
| English translation | Language model |
| Checking the Russian quotations | Fixed rules |
| Topic pages and the frequent-topics list | Fixed rules |

The collection was built over time with different models.

| Model | Summaries |
|---|---:|
| Gemma 4 12B, on our own computer | 292 |
| DeepSeek V4 Flash | 190 |
| Claude | 161 |
| Grok | 112 |
| Others | 20 |
| Not recorded | 2 |

## 5. One speech, start to finish

**[Vladimir Putin at the APEC Business Summit, 18 November 2026](https://readoutrussia.russkysong.com/d/cb05c87015/)**

1. **Statement.** A speech of 19 minutes and 38 seconds, published on the Kremlin's YouTube channel.
2. **Russian text.** The Kremlin published an [official transcript](http://kremlin.ru/events/president/transcripts/81286), so the summary works from that and not from captions.
3. **Summary.** The model divided the speech into 11 themes. The second is the resilience of the Russian economy to sanctions pressure.
4. **Quotation check.** Three quotations did not pass and were removed. This one passed:

   | Russian | English |
   |---|---|
   | Да, санкции, тарифы, экспортные ограничения все еще имеют сдерживающий эффект, но полностью затормозить рост и тем более сокрушить экономику конкурентов они уже не способны. | Yes, sanctions, tariffs, export restrictions still have a restraining effect, but they are already unable to completely stall growth and, even more so, crush the economy of competitors. |

5. **Topic page.** The heading names sanctions, so the theme also appears on the [Sanctions page](https://readoutrussia.russkysong.com/topics/sanctions/), beside statements that go back to 2011.

**What this shows:** what Putin said about sanctions that day, in his own words. **What it does not show:** whether sanctions have had the effect he describes.

## 6. What a summary can and cannot show

- **Point of view.** The summaries set out the Russian position as the speaker presents it, in the speaker's own terms, such as "special military operation". They add no rebuttal and no fact-check. This is a record of what was said, not of what is true.
- **Quotations.** The check proves that the words are in the saved text. For a transcript made by speech recognition, that text can itself contain mistakes. For 28 statements no source text is saved, so their quotations have not been checked this way.
- **Translation.** The quotation check covers the Russian only. Rely on the Russian when the exact wording matters.
- **Coverage.** The collection is a selection, not a complete record. Lavrov accounts for almost two thirds of it, and 315 of the 777 statements are from 2025 and 2026. A rise in the number of entries can mean that more was collected, not that more was said.

Open the source link before quoting a statement, and quote the Russian original.

## 7. Reuse and contact

This repository holds the code behind the site. The summaries and transcripts themselves are on the [site](https://readoutrussia.russkysong.com/).

- **Privacy:** the site uses no cookies. It counts visits with Cloudflare Web Analytics and feature use with PostHog.
- **License:** the code is under the [Apache License 2.0](LICENSE). Source texts and their translations are not covered by it; see [NOTICE](NOTICE).
- **Contact and corrections:** [admin@russkysong.com](mailto:admin@russkysong.com)
- **Sister project:** [readoutkorea](https://github.com/russkysong/readoutkorea) follows global policy language into Korean law.
