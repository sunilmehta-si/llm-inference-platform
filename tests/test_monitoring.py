"""The dashboard and the alerts ask for metrics that exist."""

import json
import re
from pathlib import Path

import yaml
from support import metric, serve

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def exported():
    """From the running app: # TYPE is there even for a counter that has not counted yet."""
    names = set()
    with serve() as c:
        for name, kind in re.findall(r"^# TYPE (\w+) (\w+)$", c.get("/metrics").text, re.M):
            ends = ("_bucket", "_sum", "_count") if kind == "histogram" else ("",)
            names |= {name + end for end in ends}
    return names


def alerts():
    (group,) = yaml.safe_load((DEPLOY / "prometheus/alerts.yaml").read_text())["groups"]
    return group["rules"]


def test_every_metric_asked_for_is_exported():
    board = json.loads((DEPLOY / "grafana/dashboards/inference.json").read_text())
    asked = [t["expr"] for panel in board["panels"] for t in panel.get("targets", [])]
    asked += [rule["expr"] for rule in alerts()]
    names = {name for expression in asked for name in re.findall(r"\bllm_\w+", expression)}
    assert len(names) >= 6 and names <= exported()


def test_readiness_is_unknown_until_it_is_asked():
    with serve() as c:
        unknown = metric(c, "llm_model_ready")
        assert unknown != unknown  # NaN
        c.get("/readyz")
        assert metric(c, "llm_model_ready") == 1
