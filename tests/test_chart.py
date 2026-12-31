"""The Helm chart as it renders, for both profiles."""

import json
import re
import shutil
import subprocess
from dataclasses import fields
from pathlib import Path

import pytest
import yaml

from gateway.config import Settings

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/inference"
ENGINE = "http://vllm.models:8000"  # an engine outside the chart, for the gateway profile
ADDRESS = {"GATEWAY_HOST", "GATEWAY_PORT"}  # read by python -m gateway, outside Settings
pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm is not installed")


def helm(*arguments):
    command = ["helm", "template", "inference", str(CHART), *arguments]
    return subprocess.run(command, capture_output=True, text=True)


def render(*values, nvidia=False, file=None):
    """The chart's objects by (kind, name without the release prefix).

    A values file comes before the --set values, which win; it then names the gateway's Secret.
    """
    profile = ["-f", str(CHART / "values-nvidia.yaml")] if nvidia else []
    key = [] if file else ["gateway.existingSecret=key"]
    given = (*key, *([] if nvidia else [f"gateway.backendUrl={ENGINE}"]))
    sets = [part for value in (*given, *values) for part in ("--set", value)]
    run = helm(*profile, *(["-f", str(file)] if file else []), *sets)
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


def test_without_its_own_engine_the_gateway_must_be_told_where_one_is():
    refused = helm("--set", "gateway.existingSecret=key")
    assert refused.returncode and "gateway.backendUrl" in refused.stderr
    assert env(render())["BACKEND_URL"] == ENGINE
    assert env(render(nvidia=True))["BACKEND_URL"] == "http://inference-engine:8001"


def test_the_engine_image_is_pinned_and_gets_the_model_first():
    engine = container(render(nvidia=True), "engine")
    assert re.fullmatch(r"vllm/vllm-openai:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", engine["image"])
    # The image runs `vllm serve`, which takes the model as its first argument.
    assert engine["args"][0] == "Qwen/Qwen2.5-7B-Instruct" and "--model" not in engine["args"]


def env(objects, name="gateway"):
    return {item["name"]: item.get("value") for item in container(objects, name)["env"]}


def test_every_gateway_setting_can_be_set_and_is_one():
    got = env(render("gateway.env.MAX_QUEUED=8", "gateway.requestTimeoutSeconds=30"))
    assert (got["MAX_QUEUED"], got["REQUEST_TIMEOUT_SECONDS"]) == ("8", "30")
    assert set(got) <= {item.metadata["env"] for item in fields(Settings)} | ADDRESS


def chart_sets():
    """The variables the gateway's template sets from values of their own."""
    template = (CHART / "templates/gateway.yaml").read_text()
    return set(re.findall(r"name: ([A-Z_]+)", template))


def env_names():
    """The names the schema takes under gateway.env."""
    schema = json.loads((CHART / "values.schema.json").read_text())
    return set(schema["properties"]["gateway"]["properties"]["env"]["propertyNames"]["enum"])


def test_gateway_env_cannot_set_what_the_chart_sets_itself():
    assert chart_sets() >= {"MAX_INFLIGHT", "MODEL_ID", *ADDRESS} and not chart_sets() & env_names()
    for name in ("MAX_INFLIGHT", "GATEWAY_API_KEY", "BACKEND_URL", *ADDRESS):
        run = helm("--set", "gateway.existingSecret=key", "--set", f"gateway.env.{name}=1")
        assert run.returncode and "schema" in run.stderr, name


def test_gateway_env_takes_no_variable_the_gateway_does_not_read():
    # MAX_QUEUE for MAX_QUEUED rendered, reached the pod and was read by nothing: no waiting line
    given = ("--set", "gateway.existingSecret=key", "--set", f"gateway.backendUrl={ENGINE}")
    assert helm(*given, "--set", "gateway.env.MAX_QUEUED=8").returncode == 0
    for name in ("MAX_QUEUE", "QUEUE_TIMEOUT", "MAX_OUTPUT_TOKEN", "LOG_LEVEL"):
        run = helm(*given, "--set", f"gateway.env.{name}=8")
        assert run.returncode and "schema" in run.stderr, name
    read = {item.metadata["env"] for item in fields(Settings)}
    assert env_names() == read - chart_sets()


def test_a_large_number_in_a_values_file_reaches_the_pod_as_a_number(tmp_path):
    values = tmp_path / "values.yaml"
    values.write_text(
        "gateway:\n  existingSecret: key\n  maxInflight: 1000000\n  requestsPerMinute: 10000000\n"
        "  requestTimeoutSeconds: 1200000\n"
        "  env: {MAX_BODY_BYTES: 1048576, QUEUE_TIMEOUT_SECONDS: 2.5, MAX_QUEUED: '8'}\n"
        "engine:\n  maxModelLen: 1048576\n  maxNumSeqs: 4\n"
    )
    objects = render(nvidia=True, file=values)
    got = env(objects)
    assert got["MAX_INFLIGHT"] == "1000000" and got["REQUESTS_PER_MINUTE"] == "10000000"
    assert got["REQUEST_TIMEOUT_SECONDS"] == "1200000" and got["MAX_BODY_BYTES"] == "1048576"
    assert (got["QUEUE_TIMEOUT_SECONDS"], got["MAX_QUEUED"]) == ("2.5", "8")
    args = container(objects, "engine")["args"]
    assert (flag(args, "--max-model-len"), flag(args, "--max-num-seqs")) == ("1048576", "4")
    names = {item.metadata["env"]: item.type for item in fields(Settings)}
    for name, value in got.items():
        if names.get(name) in (int, float):
            names[name](value)  # what Settings.from_env does with it


def test_the_gateway_listens_where_its_port_probes_and_service_look():
    objects = render()
    gateway = container(objects, "gateway")
    port = gateway["ports"][0]["containerPort"]
    assert env(objects)["GATEWAY_PORT"] == str(port) and env(objects)["GATEWAY_HOST"] == "0.0.0.0"
    for probe in ("readinessProbe", "livenessProbe"):
        assert gateway[probe]["httpGet"]["port"] == port
    assert objects["Service", "gateway"]["spec"]["ports"][0]["targetPort"] == port


def test_the_gateway_asks_for_the_model_the_engine_serves():
    # vLLM serves a model under the name it was given, unless --served-model-name says otherwise.
    model = "meta-llama/Llama-3.1-8B-Instruct"
    refused = helm(
        "-f",
        str(CHART / "values-nvidia.yaml"),
        "--set",
        "gateway.existingSecret=key",
        "--set",
        f"engine.model={model}",
    )
    assert refused.returncode and "gateway.model must be engine.model" in refused.stderr
    both = render(f"engine.model={model}", f"gateway.model={model}", nvidia=True)
    assert env(both)["MODEL_ID"] == container(both, "engine")["args"][0] == model
    named = render(
        f"engine.model={model}",
        "gateway.model=llama",
        "engine.extraArgs={--served-model-name,llama}",
        nvidia=True,
    )
    assert env(named)["MODEL_ID"] == "llama"
    outside = render("gateway.model=anything")  # an engine of its own: the gateway cannot know
    assert env(outside)["MODEL_ID"] == "anything"


def test_engine_limits_come_from_the_values():
    args = container(
        render(
            "engine.maxModelLen=8192", "engine.maxNumSeqs=16", "engine.revision=abc", nvidia=True
        ),
        "engine",
    )["args"]
    assert flag(args, "--max-model-len") == "8192" and flag(args, "--max-num-seqs") == "16"
    assert flag(args, "--revision") == "abc"
    default = container(render(nvidia=True), "engine")
    assert "--revision" not in default["args"]
    assert default["resources"]["limits"]["nvidia.com/gpu"] == "1"


def test_a_rollout_gives_every_request_its_deadline():
    for seconds in (30, 600):
        objects = render(f"gateway.requestTimeoutSeconds={seconds}")
        pause = int(container(objects, "gateway")["lifecycle"]["preStop"]["exec"]["command"][1])
        grace = pod(objects, "gateway")["terminationGracePeriodSeconds"]
        assert grace > seconds + 1 + pause  # 1: what python -m gateway adds before it gives up


def test_one_key_or_a_file_of_keys():
    assert "API_KEYS_FILE" not in env(render())
    objects = render("gateway.existingSecret=", "gateway.apiKeysSecret=clients")
    assert "GATEWAY_API_KEY" not in env(objects)
    (mount,) = container(objects, "gateway")["volumeMounts"]
    assert env(objects)["API_KEYS_FILE"].rpartition("/")[0] == mount["mountPath"]
    assert "subPath" not in mount
    assert pod(objects, "gateway")["volumes"][0]["secret"]["secretName"] == "clients"
    refused = helm()
    assert refused.returncode and "gateway.existingSecret" in refused.stderr


def secret_of(objects, name, variable):
    (item,) = [e for e in container(objects, name)["env"] if e["name"] == variable]
    return item["valueFrom"]["secretKeyRef"]


def test_the_engine_and_the_gateway_share_the_engines_key():
    objects = render("engine.apiKeySecret=engine", "engine.huggingFaceSecret=hf", nvidia=True)
    expected = {"name": "engine", "key": "VLLM_API_KEY"}
    assert secret_of(objects, "engine", "VLLM_API_KEY") == expected
    assert secret_of(objects, "gateway", "BACKEND_API_KEY") == expected
    assert secret_of(objects, "engine", "HF_TOKEN") == {"name": "hf", "key": "HF_TOKEN"}
    for name in ("engine", "gateway"):
        assert not {"VLLM_API_KEY", "BACKEND_API_KEY", "HF_TOKEN"} & set(
            env(render(nvidia=True), name)
        )


def test_a_secret_name_is_a_name_whatever_yaml_would_make_of_it(tmp_path):
    values = tmp_path / "values.yaml"
    names = {"existingSecret": "0123", "apiKeysSecret": "true", "apiKeySecret": "null"}
    values.write_text(
        f"gateway: {{existingSecret: '{names['existingSecret']}', "
        f"apiKeysSecret: '{names['apiKeysSecret']}'}}\n"
        f"engine: {{apiKeySecret: '{names['apiKeySecret']}', huggingFaceSecret: '1e3'}}\n"
    )
    objects = render(nvidia=True, file=values)
    assert secret_of(objects, "gateway", "GATEWAY_API_KEY")["name"] == "0123"  # not 83, octal
    assert pod(objects, "gateway")["volumes"][0]["secret"]["secretName"] == "true"
    assert secret_of(objects, "gateway", "BACKEND_API_KEY")["name"] == "null"
    assert secret_of(objects, "engine", "VLLM_API_KEY")["name"] == "null"
    assert secret_of(objects, "engine", "HF_TOKEN")["name"] == "1e3"
    for value in ("gateway.existingSecret=Keys", "engine.apiKeySecret=a_b"):
        run = helm("--set", "gateway.existingSecret=key", "--set", value)
        assert run.returncode and "schema" in run.stderr, value


def test_only_the_gateway_reaches_the_engine():
    objects = render(nvidia=True)
    policy = objects["NetworkPolicy", "engine"]["spec"]
    labels = {
        name: objects["Deployment", name]["spec"]["template"]["metadata"]["labels"]
        for name in ("engine", "gateway")
    }
    assert policy["podSelector"]["matchLabels"] == labels["engine"]
    (rule,) = policy["ingress"]
    assert rule["from"] == [{"podSelector": {"matchLabels": labels["gateway"]}}]
    assert rule["ports"] == [{"port": container(objects, "engine")["ports"][0]["containerPort"]}]
    monitoring = "engine.metricsFrom[0].namespaceSelector.matchLabels.team=ops"
    both = render(monitoring, nvidia=True)["NetworkPolicy", "engine"]["spec"]["ingress"][0]["from"]
    assert both[1] == {"namespaceSelector": {"matchLabels": {"team": "ops"}}}
    assert ("NetworkPolicy", "engine") not in render("engine.networkPolicy=false", nvidia=True)


def test_both_pods_give_up_what_they_do_not_need():
    objects = render(nvidia=True)
    for name in ("engine", "gateway"):
        assert pod(objects, name)["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        assert pod(objects, name)["automountServiceAccountToken"] is False
        context = container(objects, name)["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["capabilities"] == {"drop": ["ALL"]}


def test_a_dead_engine_is_restarted_and_a_loading_one_is_not():
    engine = container(render(nvidia=True), "engine")
    live, start = engine["livenessProbe"], engine["startupProbe"]
    assert live["httpGet"]["path"] == "/health"
    assert live["periodSeconds"] * live["failureThreshold"] >= 60
    assert start["periodSeconds"] * start["failureThreshold"] >= 1800  # liveness waits for this


def test_the_downloaded_weights_outlive_the_release():
    claim = render(nvidia=True)["PersistentVolumeClaim", "models"]
    assert claim["metadata"]["annotations"] == {"helm.sh/resource-policy": "keep"}
    assert "storageClassName" not in claim["spec"]
    fast = render("engine.storageClass=fast", nvidia=True)["PersistentVolumeClaim", "models"]
    assert fast["spec"]["storageClassName"] == "fast"


@pytest.mark.parametrize(
    "value",
    [
        "gateway.maxInFlight=8",  # a capital F: was ignored
        "gateway.maxInflight=0",
        "gateway.requestTimeoutSeconds=2m",
        "gateway.backendUrl=engine:8001",
        "engine.enabled=yes",
        "engnie.enabled=true",
    ],
)
def test_a_mistyped_value_stops_the_install(value):
    run = helm("--set", "gateway.existingSecret=key", "--set", value)
    assert run.returncode and "schema" in run.stderr


def test_the_schema_knows_every_value_there_is():
    schema = json.loads((CHART / "values.schema.json").read_text())["properties"]
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    for part in ("gateway", "engine"):
        assert set(values[part]) == set(schema[part]["properties"])


def test_no_service_in_the_namespace_can_set_the_engines_variables():
    # Beside a Service named vllm every pod gets VLLM_PORT=tcp://IP:PORT, and vLLM, which reads a
    # port of its own from that variable, does not start.
    assert pod(render(nvidia=True), "engine")["enableServiceLinks"] is False
