"""One version, in the package, wherever it is shown or deployed."""

import re
from pathlib import Path

from support import metric, serve

from gateway import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_the_running_gateway_says_which_version_it_is():
    with serve() as c:
        assert c.get("/openapi.json").json()["info"]["version"] == __version__
        assert metric(c, f'llm_build_info{{version="{__version__}"}}') == 1


def test_the_chart_and_the_changelog_are_at_the_package_version():
    chart = ROOT / "deploy/helm/inference"
    assert f"version: {__version__}\n" in (chart / "Chart.yaml").read_text()
    image = re.search(r"llm-inference-platform:v?(\S+)", (chart / "values.yaml").read_text())
    assert image.group(1) == __version__
    released = re.search(r"^## \[(\d\S*)\]", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert released.group(1) == __version__
