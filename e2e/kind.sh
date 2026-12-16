#!/usr/bin/env bash
# The Helm chart on a kind cluster, with the stub in place of vLLM (a real engine needs a GPU). It checks what
# rendering the chart cannot: that the pods start under their security contexts, that the network policy holds,
# that a key is rotated in place, and that a rollout does not cut an answer.
#
# It creates its own cluster and talks only to that cluster's context, never the current one. Meant for CI.
set -euo pipefail
cd "$(dirname "$0")/.."
. e2e/kind.env
ctx="kind-$KIND_CLUSTER"
ns=e2e
k() { kubectl --context "$ctx" -n "$ns" "$@"; }
client() { k exec client -- python /client.py "$@"; }
ok() { echo "ok   $*"; }
fail() { echo "FAIL $*"; exit 1; }
expect() { [ "$2" = "$3" ] && ok "$1: $3" || fail "$1: expected $2, got $3"; }
# Made up for this cluster; the gateway refuses keys under 24 characters.
shop=sk-e2e-shop-000000000000
shop_new=sk-e2e-shop-111111111111
search=sk-e2e-search-0000000000
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

kind create cluster --name "$KIND_CLUSTER" --image "$KIND_NODE_IMAGE" --wait 120s
docker build -t llm-inference-platform:e2e .
docker build -t stub-engine:e2e -f e2e/stub.Dockerfile \
  --build-arg PYTHON="$(sed -n 's/^FROM \(python:[^ ]*\).*/\1/p' Dockerfile)" .
kind load docker-image --name "$KIND_CLUSTER" llm-inference-platform:e2e stub-engine:e2e

kubectl --context "$ctx" create namespace "$ns"
printf 'shop:%s\nsearch:%s\n' "$shop" "$search" > "$work/api-keys"
k create secret generic clients --from-file=api-keys="$work/api-keys"
k create secret generic engine --from-literal=VLLM_API_KEY=sk-e2e-engine
k run client --image=stub-engine:e2e --command -- sleep infinity
helm install inference deploy/helm/inference --kube-context "$ctx" -n "$ns" -f e2e/values.yaml
k wait --for=condition=Ready pod/client --timeout=60s
for name in engine gateway; do k rollout status "deploy/inference-$name" --timeout=180s; done

expect "a client with its key" 200 "$(client ask "$shop")"
expect "an unknown key" 401 "$(client ask sk-wrong)"
expect "the gateway reaches the engine" 200 "$(client reach http://inference-gateway:8000/readyz)"
expect "another pod does not" unreachable "$(client reach http://inference-engine:8001/health)"
k logs deploy/inference-gateway | grep -q '"client": "shop", "mode": "json", "outcome": "success"' \
  || fail "no log line for the request"
ok "the request is in the gateway's log"

# An answer of about 54 s, longer than the 30 s Kubernetes gives a pod by default, while the gateway is replaced.
client stream "$search" 180 > "$work/stream" & reader=$!
for _ in $(seq 100); do grep -q started "$work/stream" && break; sleep 0.2; done
grep -q started "$work/stream" || fail "the stream did not start"
k rollout restart deploy/inference-gateway
k rollout status deploy/inference-gateway --timeout=60s
kill -0 "$reader" 2> /dev/null || fail "the stream ended before the rollout did, so this proves nothing"
wait "$reader" || fail "the rollout broke the stream"
expect "an answer across a rollout" "words=180 done=True" "$(tail -1 "$work/stream")"

# The kubelet updates a mounted Secret within about a minute, and the gateway looks at the file every 5 s.
pods() { k get pods -l app=inference-gateway -o name | wc -l; }
restarts() {
  k get pods -l app=inference-gateway \
    -o jsonpath='{range .items[*]}{.metadata.name} restarts={.status.containerStatuses[0].restartCount}{end}'
}
for _ in $(seq 50); do [ "$(pods)" -eq 1 ] && break; sleep 0.5; done  # the old pod, now without a stream
before=$(restarts)
printf 'shop:%s\nsearch:%s\n' "$shop_new" "$search" > "$work/api-keys"
k create secret generic clients --from-file=api-keys="$work/api-keys" --dry-run=client -o yaml | k apply -f -
for _ in $(seq 60); do [ "$(client ask "$shop_new")" = 200 ] && break; sleep 2; done
expect "the new key" 200 "$(client ask "$shop_new")"
expect "the old key" 401 "$(client ask "$shop")"
expect "the same pod, not restarted" "$before" "$(restarts)"
