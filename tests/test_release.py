"""The package version, unless it is a development one, has its entry in the release notes."""

import re
from pathlib import Path

from karazhan import __version__

NOTES = Path(__file__).resolve().parent.parent / "RELEASE_NOTES.md"


def test_the_version_has_its_entry_in_the_release_notes() -> None:
    if ".dev" in __version__:
        return
    base = re.match(r"\d+\.\d+\.\d+", __version__)
    assert base is not None, __version__
    assert f"\n## [{base.group()}]" in NOTES.read_text(encoding="utf-8")
