"""Request validation and the shape of an instance as returned by the API."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

from .catalog import CATALOG, DEFAULT_IMAGES, KINDS

NAME_RX = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$")
IMAGE_RX = re.compile(r"^[\w./:@-]{3,200}$")


class ValidationError(ValueError):
    pass


@dataclass
class LaunchRequest:
    tenant: str
    name: str
    kind: str = "job"
    gpu_type: str = "t4"
    gpus: int = 1
    image: str = ""
    command: list[str] = field(default_factory=list)
    max_hours: float = 4.0
    env: dict = field(default_factory=dict)

    @classmethod
    def parse(cls, body: dict) -> "LaunchRequest":
        errors = []
        tenant = str(body.get("tenant", "")).strip().lower()
        name = str(body.get("name", "")).strip().lower() or "run-" + secrets.token_hex(2)
        kind = body.get("kind", "job")
        gpu_type = body.get("gpu_type", "t4")
        try:
            gpus = int(body.get("gpus", 1))
        except (TypeError, ValueError):
            gpus = 0
        try:
            max_hours = float(body.get("max_hours", 4))
        except (TypeError, ValueError):
            max_hours = 0
        image = str(body.get("image") or DEFAULT_IMAGES.get(kind, "")).strip()
        command = body.get("command") or []
        if isinstance(command, str):
            command = ["/bin/sh", "-c", command]
        env = body.get("env") or {}

        if not NAME_RX.match(tenant):
            errors.append("tenant must be lowercase letters, digits or '-' (max 32)")
        if not NAME_RX.match(name):
            errors.append("name must be lowercase letters, digits or '-' (max 32)")
        if kind not in KINDS:
            errors.append(f"kind must be one of {sorted(KINDS)}")
        if gpu_type not in CATALOG:
            errors.append(f"gpu_type must be one of {sorted(CATALOG)}")
        elif not 1 <= gpus <= CATALOG[gpu_type].gpus_per_node:
            errors.append(f"gpus must be 1-{CATALOG[gpu_type].gpus_per_node} for {gpu_type} (one node)")
        if not 0.01 <= max_hours <= 72:
            errors.append("max_hours must be between 0.01 and 72")
        if not IMAGE_RX.match(image):
            errors.append("image is not a valid container image reference")
        if kind == "job" and not command:
            errors.append("a training job needs a command")
        if not isinstance(env, dict) or any(not re.match(r"^[A-Z_][A-Z0-9_]*$", str(k)) for k in env):
            errors.append("env must be an object of UPPER_CASE names")
        if errors:
            raise ValidationError("; ".join(errors))
        return cls(tenant, name, kind, gpu_type, gpus, image, [str(c) for c in command], max_hours,
                   {str(k): str(v) for k, v in env.items()})

    @property
    def cost_per_hour(self) -> float:
        return round(CATALOG[self.gpu_type].usd_per_gpu_hour * self.gpus, 2)


def instance_id(tenant: str, name: str) -> str:
    return f"{tenant}--{name}"


def split_id(iid: str) -> tuple[str, str]:
    if "--" not in iid:
        raise ValidationError("bad instance id")
    tenant, name = iid.split("--", 1)
    return tenant, name
