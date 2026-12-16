"""What a pushed tag publishes."""

import re
from pathlib import Path

import pytest

from gateway import __version__
from scripts.release_notes import CHANGELOG, notes

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def test_the_notes_are_the_changelogs_section():
    text = notes(f"v{__version__}", CHANGELOG.read_text())
    assert text and "\n## [" not in text
    changelog = "# C\n\n## [1.1.0] - d\n\nNew.\n\n## [1.0.0] - d\n\nOld.\n"
    assert notes("v1.1.0", changelog, "1.1.0") == "New."
    assert notes("v1.0.0", changelog, "1.0.0") == "Old."


@pytest.mark.parametrize("tag, version", [("v1.1.0", "1.0.0"), ("1.0.0", "1.0.0"), ("v9", "9")])
def test_a_tag_that_is_not_the_version_or_has_no_notes_stops_the_release(tag, version):
    with pytest.raises(SystemExit):
        notes(tag, "## [1.0.0]\n\nOld.\n", version)


def test_every_action_is_pinned_to_a_commit():
    for path in WORKFLOWS.glob("*.yaml"):
        for action in re.findall(r"uses: (\S+)", path.read_text()):
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action), (path.name, action)
