"""The changelog's section for a tag, after checking the tag against the package version.

python -m scripts.release_notes v0.3.0 > notes.md
"""

import re
import sys
from pathlib import Path

from gateway import __version__

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"


def notes(tag: str, changelog: str, version: str = __version__) -> str:
    if tag != f"v{version}":
        raise SystemExit(f"The tag is {tag}, the package is {version}")
    pattern = rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)"
    section = re.search(pattern, changelog, re.M | re.S)
    if not section or not section.group(1).strip():
        raise SystemExit(f"CHANGELOG.md has nothing for {version}")
    return section.group(1).strip()


if __name__ == "__main__":
    print(notes(sys.argv[1], CHANGELOG.read_text()))
