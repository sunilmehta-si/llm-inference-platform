# Kubernetes deployment blueprint

The chart supports a gateway-only deployment or a gateway with one NVIDIA vLLM engine.
It is a blueprint for a Linux cluster; the Mac demo executes model inference natively.
CI installs the chart on kind with a stub in place of vLLM; nothing here has run on an NVIDIA node.

## Prerequisites

- A Linux Kubernetes cluster with NVIDIA drivers and a working device plugin/GPU Operator.
- A node with enough GPU memory for the selected checkpoint plus KV cache and runtime overhead.
- A default storage class for the model-cache PVC.
- Access to `ghcr.io` for the gateway image, or an image of your own set as `gateway.image`.
- Engine image and model license reviewed for your intended use. The chart pins vLLM v0.34.0 by digest;
  on 16 December 2026 the OSV database listed no known vulnerability for it.

Create a local Kubernetes Secret
from the private configuration without putting its value in shell history or Helm values:

```bash
set -a
source .env
set +a
.venv/bin/python -c 'import json,os; print(json.dumps({"apiVersion":"v1","kind":"Secret","metadata":{"name":"inference-gateway-key"},"stringData":{"GATEWAY_API_KEY":os.environ["GATEWAY_API_KEY"]}}))' \
  | kubectl apply -f -

helm upgrade --install inference deploy/helm/inference \
  -f deploy/helm/inference/values-nvidia.yaml \
  --set gateway.existingSecret=inference-gateway-key
```

For a key per client, put `name:key` lines in a file and mount them instead:

```bash
kubectl create secret generic inference-clients --from-file=api-keys=./api-keys
helm upgrade --install inference deploy/helm/inference \
  -f deploy/helm/inference/values-nvidia.yaml \
  --set gateway.apiKeysSecret=inference-clients
```

To rotate, change the Secret. The kubelet updates the mounted file within about a minute and the gateway
reads it again without a restart.

Only run these commands in your intended cluster/namespace. No cluster provisioning or GPU
workload deployment is performed automatically by project setup.

Check rollout, logs, GPU assignment, readiness, and a smoke request before recording results.
The example uses an unquantized NVIDIA checkpoint distinct from the quantized MLX checkpoint;
benchmark comparisons must document that difference. The engine can take many minutes to
download/load weights, so the startup probe allows a long initialization window.

For an existing backend, omit `values-nvidia.yaml` and set `gateway.backendUrl` and
`gateway.model` to match it; without either, the install stops and says so. With the chart's own
engine, the gateway finds it by the release name. To serve another model there, set `engine.model`
and `gateway.model` alike: vLLM serves a model under the name it was given, so the install stops if
they differ, unless `engine.extraArgs` gives a `--served-model-name`.

## Scope

- Gateway runs as a non-root user with a read-only root filesystem and one replica.
- Model cache uses a PVC. GPU allocation requests `nvidia.com/gpu: 1`.
- The engine is an internal ClusterIP service. A NetworkPolicy lets only the gateway in, where the cluster
  enforces policies; `engine.apiKeySecret` also makes the engine ask for a key. Add your Prometheus to
  `engine.metricsFrom` if it scrapes the engine.
- Metrics, TLS ingress, secrets management, autoscaling, and NVIDIA monitoring need integration
  with your cluster's platform. None are implicitly provisioned by this chart.
