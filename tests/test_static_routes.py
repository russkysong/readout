#!/usr/bin/env python3
"""Self-check: static tab pages must be directories, not extensionless downloads."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    template = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    failures = []
    # One merged "Digests" tab links to /. /youtube/ and /articles/
    # are no longer linked but still served for old links, so they must stay directories.
    if 'href="/">Digests</a>' not in template:
        failures.append("template Digests tab link / missing")
    for route in ("youtube", "articles"):
        if (ROOT / "public" / route).is_file():
            failures.append(f"public/{route} is an extensionless file")
        if (ROOT / "public" / route).exists() and not (ROOT / "public" / route / "index.html").is_file():
            failures.append(f"public/{route}/index.html missing")

    # Navigable short routes must not be extensionless files (CF → octet-stream → download)
    public = ROOT / "public"
    for prefix in ("t", "d"):
        d = public / prefix
        if not d.is_dir():
            continue
        for path in d.iterdir():
            if path.is_file() and not path.suffix:
                failures.append(
                    f"public/{prefix}/{path.name} is extensionless (should be …/index.html)"
                )
                break

    headers = public / "_headers"
    if public.exists() and not headers.is_file():
        failures.append("public/_headers missing (Content-Type for /t /d)")
    elif headers.is_file():
        body = headers.read_text(encoding="utf-8")
        for needle in ("/t/*", "/d/*", "text/html"):
            if needle not in body:
                failures.append(f"public/_headers missing {needle!r}")

    if failures:
        print("FAIL")
        for f in failures:
            print(" -", f)
        raise SystemExit(1)
    print("PASS")


if __name__ == "__main__":
    main()
