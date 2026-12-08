#!/usr/bin/env bash
# Advertise simulated GPUs (nvidia.com/gpu extended resource) on the kind "GPU" workers,
# so the Kubernetes scheduler, quotas and the platform behave exactly as on real GPU nodes.
set -euo pipefail
declare -A PER_TYPE=([a10g]=4 [t4]=1)
for node in $(kubectl get nodes -l gpu.platform/type -o name); do
  type=$(kubectl get "$node" -o jsonpath='{.metadata.labels.gpu\.platform/type}')
  n=${PER_TYPE[$type]:-1}
  kubectl patch "$node" --subresource=status --type=json \
    -p "[{\"op\":\"add\",\"path\":\"/status/capacity/nvidia.com~1gpu\",\"value\":\"$n\"}]"
  echo "$node: $n x $type (simulated)"
done
