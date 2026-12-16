"""The Helm chart as it renders, for both profiles."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/inference"
pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm is not installed")


def helm(*arguments):
    command = ["helm", "template", "inference", str(CHART), *arguments]
    return subprocess.run(command, capture_output=True, text=True)


def render(*values, nvidia=False):
    """The chart's objects by (kind, name without the release prefix)."""
    profile = ["-f", str(CHART / "values-nvidia.yaml")] if nvidia else []
    sets = [part for value in ("gateway.existingSecret=key", *values) for part in ("--set", value)]
    run = helm(*profile, *sets)
    assert run.returncode == 0, run.stderr
    objects = [document for document in yaml.safe_load_all(run.stdout) if document]
    return {(o["kind"], o["metadata"]["name"].removeprefix("inference-")): o for o in objects}


def pod(objects, name):
    return objects["Deployment", name]["spec"]["template"]["spec"]


def container(objects, name):
    return pod(objects, name)["containers"][0]


def flag(args, name):
    return args[args.index(name) + 1]


def test_the_gateway_profile_has_no_engine():
    assert {name for _, name in render()} == {"gateway"}
    assert ("Deployment", "engine") in render(nvidia=True)


def test_the_engine_image_is_pinned_and_gets_the_model_first():
    engine = container(render(nvidia=True), "engine")
    assert re.fullmatch(r"vllm/vllm-openai:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", engine["image"])
    # The image runs `vllm serve`, which takes the model as its first argument.
    assert engine["args"][0] == "Qwen/Qwen2.5-7B-Instruct" and "--model" not in engine["args"]
