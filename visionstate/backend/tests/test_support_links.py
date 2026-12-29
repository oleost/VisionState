"""The ways to support VisionState (.github/FUNDING.yml) are the same everywhere they are shown, and
the support line is at the top of every release's notes."""

import importlib.util
import re

import pytest

from .test_docs import REPO

pytestmark = pytest.mark.skipif(not (REPO / "CLAUDE.md").exists(), reason="no repository checkout")

PROFILE_URLS = {
    "github": "https://github.com/sponsors/{}",
    "buy_me_a_coffee": "https://buymeacoffee.com/{}",
    "patreon": "https://www.patreon.com/{}",
}
SHOWN_IN = [
    "visionstate/CHANGELOG.md",  # its preamble: every release's notes
    "visionstate/DOCS.md",
    "visionstate/README.md",
    "README.md",
    "visionstate/frontend/src/lib/ui.ts",  # Settings → Support VisionState
]


def support_urls() -> set[str]:
    funding = (REPO / ".github" / "FUNDING.yml").read_text(encoding="utf-8")
    accounts = dict(re.findall(r"^(\w+):\s*(\S+)", funding, re.MULTILINE))
    assert set(accounts) == set(PROFILE_URLS), "a new kind of account in FUNDING.yml: add its URL here"
    return {PROFILE_URLS[kind].format(name) for kind, name in accounts.items()}


@pytest.mark.parametrize("path", SHOWN_IN)
def test_every_place_shows_every_way_to_support(path):
    text = (REPO / path).read_text(encoding="utf-8")
    shown = set(re.findall(r"https://(?:github\.com/sponsors|buymeacoffee\.com|www\.patreon\.com)/[\w-]+", text))
    assert shown == support_urls(), path


def release_notes_module():
    spec = importlib.util.spec_from_file_location("release_notes", REPO / "scripts" / "release_notes.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_notes_start_with_the_support_line():
    notes = release_notes_module()
    changelog = "# Changelog\n\nSupport us: [x](https://example.com)\n\n## 1.1.0b1\n\nNew.\n\n## 1.0.0\n\nOld.\n"
    assert notes.release_notes("1.1.0b1", changelog) == "Support us: [x](https://example.com)\n\n---\n\nNew.\n"
    assert notes.release_notes("1.0.0", changelog).endswith("---\n\nOld.\n")
    # A stable entry holds the line itself (Home Assistant's update dialog shows only entries): not twice.
    line = "Support us: [x](https://example.com)"
    held = changelog.replace("Old.", f"{line}\n\nOld.")
    assert notes.release_notes("1.0.0", held) == f"{line}\n\nOld.\n"
    with pytest.raises(ValueError, match="1.2.0"):
        notes.release_notes("1.2.0", changelog)
    # The real changelog: its newest entry, under the support line with every way to support.
    text = (REPO / "visionstate" / "CHANGELOG.md").read_text(encoding="utf-8")
    newest = re.search(r"^## (\S+)", text, re.MULTILINE)
    assert newest
    top = notes.release_notes(newest.group(1), text).split("\n---\n")[0]
    assert all(url in top for url in support_urls())
