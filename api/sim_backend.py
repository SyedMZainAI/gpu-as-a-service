"""
In-memory simulation of the platform (BACKEND=sim): same API as the Kubernetes backend,
with a toy scheduler, GPU pool, quotas, time limits and metering. Used for unit tests
and for trying the dashboard without a cluster. Time can be sped up with SIM_SPEED.
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from .catalog import CATALOG
from .errors import Conflict, NotFound, QuotaError
from .models import LaunchRequest, instance_id, split_id

DEFAULT_QUOTA = int(os.environ.get("DEFAULT_TENANT_GPU_QUOTA", "4"))
SPEED = float(os.environ.get("SIM_SPEED", "1"))   # 60 = one simulated minute per second


def _now():
    return datetime.now(timezone.utc)


class SimBackend:
    name = "simulation"

    def __init__(self, pool: dict[str, list[int]] | None = None, start_delay: float = 2.0):
        # gpu_type -> GPUs per node, e.g. {"t4": [1, 1], "a10g": [4]}
        self.nodes = [{"name": f"ip-10-0-{i}-{t}", "type": t, "gpus": g}
                      for t, caps in (pool or {"t4": [1, 1], "l4": [1], "a10g": [4], "a100": [8]}).items()
                      for i, g in enumerate(caps)]
        self.start_delay = start_delay
        self.tenants_ = {}
        self.instances = {}
        self.ledger = {}
        self.lock = threading.RLock()

    # --------------------------------------------------------------- tenants
    def ensure_tenant(self, tenant, gpu_quota=None):
        with self.lock:
            self.tenants_.setdefault(tenant, {"gpu_quota": DEFAULT_QUOTA})
            self.ledger.setdefault(tenant, [])
            if gpu_quota is not None:
                self.tenants_[tenant]["gpu_quota"] = gpu_quota
            return self._tenant_info(tenant)

    def _active(self, inst):
        return inst["status"] in ("Queued", "Waiting for GPU", "Starting", "Running")

    def _tenant_info(self, tenant):
        used = sum(i["gpus"] for i in self.instances.values() if i["tenant"] == tenant and self._active(i))
        return {"tenant": tenant, "namespace": f"t-{tenant}", "gpu_quota": self.tenants_[tenant]["gpu_quota"],
                "gpus_in_use": used}

    def tenants(self):
        self._tick()
        return [self._tenant_info(t) | {"usage": self.usage(t)} for t in sorted(self.tenants_)]

    # --------------------------------------------------------------- lifecycle
    def launch(self, req: LaunchRequest):
        with self.lock:
            self.ensure_tenant(req.tenant)
            iid = instance_id(req.tenant, req.name)
            if iid in self.instances and self._active(self.instances[iid]):
                raise Conflict(f"instance {req.name} already exists for {req.tenant}")
            info = self._tenant_info(req.tenant)
            if info["gpus_in_use"] + req.gpus > info["gpu_quota"]:
                raise QuotaError(f"GPU quota exceeded for {req.tenant}: {info['gpus_in_use']}/{info['gpu_quota']} "
                                 f"GPUs in use, requested {req.gpus}")
            m = re.search(r"(?:EPOCHS|epochs)[= ](\d+)", " ".join(req.command) + " " + str(req.env))
            run_s = (int(m.group(1)) * 3 if m else 30) if req.kind == "job" else None
            self.instances[iid] = {
                "id": iid, "tenant": req.tenant, "name": req.name, "kind": req.kind, "gpu_type": req.gpu_type,
                "gpus": req.gpus, "image": req.image, "status": "Queued", "detail": "", "node": None,
                "created": _now(), "started": None, "finished": None, "cost_per_hour": req.cost_per_hour,
                "max_hours": req.max_hours, "_run_s": run_s, "_log": [], "command": req.command,
            }
            self._tick()
            return {"id": iid, "status": self.instances[iid]["status"], "cost_per_hour": req.cost_per_hour}

    def _free(self, node):
        used = sum(i["gpus"] for i in self.instances.values() if i["node"] == node["name"] and i["status"] in ("Starting", "Running"))
        return node["gpus"] - used

    def _tick(self):
        """Advance the simulation: schedule, start, finish and expire instances."""
        with self.lock:
            now = _now()
            for i in sorted(self.instances.values(), key=lambda x: x["created"]):
                age = (now - i["created"]).total_seconds()
                if i["status"] in ("Queued", "Waiting for GPU"):
                    node = next((n for n in self.nodes if n["type"] == i["gpu_type"] and self._free(n) >= i["gpus"]), None)
                    if node:
                        i.update(status="Starting", node=node["name"], detail="pulling image")
                        i["_sched"] = now
                    elif age > 0.5:
                        i.update(status="Waiting for GPU", detail=f"0/{len(self.nodes)} nodes have {i['gpus']} free "
                                                                   f"{i['gpu_type']} GPU(s); autoscaler adding a node")
                if i["status"] == "Starting" and (now - i["_sched"]).total_seconds() >= self.start_delay:
                    i.update(status="Running", started=now, detail="")
                    i["_log"].append(f"[{now:%H:%M:%S}] container started on {i['node']} with {i['gpus']}x {CATALOG[i['gpu_type']].gpu}")
                if i["status"] == "Running":
                    ran = (now - i["started"]).total_seconds() * SPEED
                    if i["kind"] == "job":
                        epochs_done = min(int(ran // 3), (i["_run_s"] or 30) // 3)
                        while len(i["_log"]) - 1 < epochs_done:
                            e = len(i["_log"])
                            i["_log"].append(f"epoch {e}: loss={2.3 / (e + 0.5):.4f} acc={1 - 0.6 / (e + 1):.3f}")
                        if ran >= (i["_run_s"] or 30):
                            i.update(status="Completed", finished=now)
                            i["_log"].append("training finished, checkpoint saved to /scratch/model.pt")
                    if i["status"] == "Running" and ran >= i["max_hours"] * 3600:
                        i.update(status="Expired", finished=now, detail="max_hours reached: stopped automatically")

    def _public(self, i):
        end = i["finished"] or _now()
        hours = ((end - i["started"]).total_seconds() * SPEED / 3600) if i["started"] else 0
        out = {k: v for k, v in i.items() if not k.startswith("_") and k != "command"}
        for k in ("created", "started", "finished"):
            out[k] = i[k].isoformat() if i[k] else None
        out["gpu_hours"] = round(hours * i["gpus"], 3)
        out["cost"] = round(hours * i["cost_per_hour"], 2)
        out["expires_at"] = (i["started"] + timedelta(seconds=i["max_hours"] * 3600 / SPEED)).isoformat() if i["started"] else None
        if i["kind"] == "notebook":
            out["connect"] = f"kubectl -n t-{i['tenant']} port-forward svc/{i['name']} 8888:8888"
        return out

    def list(self, tenant=None):
        self._tick()
        with self.lock:
            rows = [self._public(i) for i in self.instances.values() if tenant in (None, i["tenant"])]
        return sorted(rows, key=lambda r: r["created"], reverse=True)

    def get(self, iid):
        self._tick()
        if iid not in self.instances:
            raise NotFound(iid)
        return self._public(self.instances[iid])

    def logs(self, iid, tail=200):
        if iid not in self.instances:
            raise NotFound(iid)
        self._tick()
        return "\n".join(self.instances[iid]["_log"][-tail:]) or "(no logs yet)"

    def delete(self, iid):
        with self.lock:
            inst = self.get(iid)
            tenant, _ = split_id(iid)
            self.ledger[tenant].append(inst)
            del self.instances[iid]
            return {"id": iid, "status": "Stopping", "gpu_hours": inst["gpu_hours"], "cost": inst["cost"]}

    def usage(self, tenant):
        rows = self.ledger.get(tenant, []) + [self._public(i) for i in self.instances.values() if i["tenant"] == tenant]
        return {"gpu_hours": round(sum(r["gpu_hours"] for r in rows), 3), "cost": round(sum(r["cost"] for r in rows), 2),
                "instances": len(rows)}

    def pool(self):
        self._tick()
        out = {}
        for n in self.nodes:
            row = out.setdefault(n["type"], {"gpu_type": n["type"], "gpu": CATALOG[n["type"]].gpu, "nodes": 0,
                                             "gpus_total": 0, "gpus_used": 0})
            row["nodes"] += 1
            row["gpus_total"] += n["gpus"]
            row["gpus_used"] += n["gpus"] - self._free(n)
        return list(out.values())
