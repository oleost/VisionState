"""Print a release's notes for GitHub: the support line at the top of visionstate/CHANGELOG.md, then
the version's entry.

    python scripts/release_notes.py 0.17.0b2 > notes.md

CI uses it for every beta release, and the stable release step in docs/RELEASING.md too, so the
support line is at the top of every release. It is the CHANGELOG's own preamble (between
"# Changelog" and the first entry). Home Assistant's update dialog shows only the entries, so a stable
entry holds the line itself; it is then not put there twice.
"""

from __future__ import annotations

import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "visionstate" / "CHANGELOG.md"


def release_notes(version: str, text: str) -> str:
    """The notes of ``version``; ValueError when the changelog has no entry for it."""
    preamble: list[str] = []
    entry: list[str] = []
    part = "title"
    for line in text.splitlines():
        if line.startswith("# "):
            part = "preamble"
        elif line.startswith("## "):
            part = "entry" if line == f"## {version}" else "other"
        elif part == "preamble":
            preamble.append(line)
        elif part == "entry":
            entry.append(line)
    if not "".join(entry).strip():
        raise ValueError(f"no '## {version}' entry in {CHANGELOG.name}")
    top = "\n".join(preamble).strip()
    body = "\n".join(entry).strip()
    if top and body.startswith(top):
        return f"{body}\n"
    return f"{top}\n\n---\n\n{body}\n" if top else f"{body}\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        sys.stdout.write(release_notes(sys.argv[1], CHANGELOG.read_text(encoding="utf-8")))
    except ValueError as err:
        sys.exit(f"error: {err}")
