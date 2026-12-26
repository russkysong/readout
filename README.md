# readoutrussia

readoutrussia collects digests of official Russian press: the Kremlin, the foreign ministry, and selected video transcripts. Each digest pairs English summaries and translations of the quoted statements with the Russian original, theme by theme.

Live: [readoutrussia.russkysong.com](https://readoutrussia.russkysong.com)

The Russian text is primary, and the English is a translation and summary of it. Each digest has a full edition and a short one.

## What it does

- `discover.py` finds new talks on official YouTube channels and on mid.ru, reads the
  text or captions, and writes a digest for each one.
- `analyzer.py` does the same for a single video, web page or text file.
- `app.py` opens a dashboard in your browser to read, filter and search the digests.

The digests are written by a language model that runs on your own computer through
[Ollama](https://ollama.com/download). Every quotation is checked word for word
against the source text, and a quotation that does not match is corrected or left
out.

This repository has the code only. The digests on the website are not included, so
your dashboard is empty until you write your first digest.

## Install

You need Git, Python 3.10 or newer, and Ollama.

macOS and Linux:

```bash
git clone https://github.com/russkysong/readoutrussia.git
cd readoutrussia
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
ollama pull gemma4:12b
```

Windows (PowerShell):

```powershell
git clone https://github.com/russkysong/readoutrussia.git
cd readoutrussia
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull gemma4:12b
```

The model needs about 8 GB of disk space and a computer with 16 GB of memory.

## Write your first digest

Save a Russian speech as a text file, for example `speech.txt`, and run:

```bash
READOUT_MODEL=gemma4:12b .venv/bin/python analyzer.py --text-file speech.txt --title "Название" --date 2026-12-26
```

On Windows, set the model first:

```powershell
$env:READOUT_MODEL = "gemma4:12b"
.\.venv\Scripts\python.exe analyzer.py --text-file speech.txt --title "Название" --date 2026-12-26
```

The digest is saved in `digests/`. For a YouTube video with Russian captions, use
`--youtube` and the address of the video in place of `--text-file`.

## Read the digests

```bash
.venv/bin/python app.py
```

Open `http://127.0.0.1:5100/`. Press Ctrl-C in the terminal to stop it. To use
another port, set `PORT`.

The home page lists every digest, newest first. Filter it by speaker or topic, or
search by title and keyword. RU/EN switches the language of the titles. Each digest
has a summary view, and a transcript view when its transcript is saved.

## Follow the official channels

```bash
READOUT_MODEL=gemma4:12b .venv/bin/python discover.py --skip-midru
```

This checks the channels in `channels.txt` and `channels_extra.txt` and writes a
digest for every new talk. A long talk can take an hour or more.

Optional parts:

- **Videos without captions:** `pip install faster-whisper`, and install
  [ffmpeg](https://ffmpeg.org/download.html).
- **Pages on mid.ru and kremlin.ru:** `pip install -r requirements-browser.txt`, then
  `python -m invisible_playwright fetch`. Leave out `--skip-midru` to include mid.ru.
- **Keyword map and topic links:** `python scripts/devtools/build_keyword_map.py`, and
  `python scripts/devtools/build_topics.py` after `ollama pull bge-m3`.

Run these with the Python in `.venv`, as above.

## Development

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest
```

| Path | Content |
| --- | --- |
| `digest_pipeline.py`, `local_model.py` | Digest writing and the calls to Ollama |
| `verify_quotes.py`, `bilingual_contract.py` | Checks on quotations and on the two languages |
| `templates/`, `static/`, `topics/` | The dashboard and its topic pages |
| `scripts/` | Tools for transcripts, keywords and quotation checks |
| `tests/` | Tests |

## License

Code: [Apache License 2.0](LICENSE). The news texts, transcripts, and their translations are not covered by it; see [NOTICE](NOTICE).
