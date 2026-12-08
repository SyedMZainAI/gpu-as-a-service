"""GPU catalog: what clients can request and how it maps onto the cluster."""
from __future__ import annotations

from dataclasses import asdict, dataclass

GPU_RESOURCE = "nvidia.com/gpu"
TYPE_LABEL = "gpu.platform/type"          # node label set by the Terraform node groups
TENANT_LABEL = "gpu.platform/tenant"
INSTANCE_LABEL = "gpu.platform/instance"
MANAGED_LABEL = "gpu.platform/managed"


@dataclass(frozen=True)
class GpuType:
    key: str
    gpu: str
    memory_gb: int
    aws_instance: str
    gpus_per_node: int
    usd_per_gpu_hour: float   # illustrative list price per GPU; set your own in values.yaml / env


CATALOG = {
    "t4": GpuType("t4", "NVIDIA T4", 16, "g4dn.xlarge", 1, 0.53),
    "l4": GpuType("l4", "NVIDIA L4", 24, "g6.xlarge", 1, 0.80),
    "a10g": GpuType("a10g", "NVIDIA A10G", 24, "g5.12xlarge", 4, 1.42),
    "a100": GpuType("a100", "NVIDIA A100 40GB", 40, "p4d.24xlarge", 8, 4.10),
}

KINDS = {
    "job": "Training job: runs a command to completion, then frees the GPUs",
    "notebook": "Jupyter notebook: interactive workspace until stopped or expired",
}

DEFAULT_IMAGES = {
    "job": "gpuaas/example-trainer:dev",
    "notebook": "quay.io/jupyter/base-notebook:latest",
}


def catalog_json() -> list[dict]:
    return [asdict(g) for g in CATALOG.values()]
