#!/usr/bin/env bash
# Full local platform: kind cluster + simulated GPUs + images + Helm release.
#   ./scripts/kind-up.sh   then open http://localhost:8080
set -euo pipefail
cd "$(dirname "$0")/.."
kind get clusters | grep -q '^gpuaas$' || kind create cluster --config k8s/kind/cluster.yaml --wait 120s
./scripts/fake-gpus.sh
docker build -t gpuaas/api:dev .
docker build -t gpuaas/example-trainer:dev examples
kind load docker-image gpuaas/api:dev gpuaas/example-trainer:dev --name gpuaas
helm upgrade --install gpu-platform charts/gpu-platform -n gpu-platform --create-namespace --wait
echo "Dashboard: kubectl -n gpu-platform port-forward svc/gpu-platform 8080:80  ->  http://localhost:8080"
