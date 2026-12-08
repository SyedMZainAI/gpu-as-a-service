"""
Kubernetes backend: turns API requests into tenant-isolated GPU workloads.

Per tenant (client):  Namespace t-<tenant> + ResourceQuota on nvidia.com/gpu + LimitRange
                      + NetworkPolicy (no traffic from other tenants) + usage ledger ConfigMap
Per instance:         Job (training) or Pod + Service (notebook), with
                      - nodeSelector gpu.platform/type=<type> and the GPU taint toleration
                      - resources.limits nvidia.com/gpu = N
                      - activeDeadlineSeconds = max_hours  (hard stop: no forgotten GPUs)
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from .errors import Conflict, NotFound, QuotaError
from .catalog import CATALOG, GPU_RESOURCE, INSTANCE_LABEL, MANAGED_LABEL, TENANT_LABEL, TYPE_LABEL
from .models import LaunchRequest, instance_id, split_id

DEFAULT_QUOTA = int(os.environ.get("DEFAULT_TENANT_GPU_QUOTA", "4"))
PLATFORM_NS = os.environ.get("PLATFORM_NAMESPACE", "gpu-platform")


def ns(tenant: str) -> str:
    return f"t-{tenant}"


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat() if dt else None


class K8sBackend:
    name = "kubernetes"

    def __init__(self):
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()
        self.core = client.CoreV1Api()
        self.batch = client.BatchV1Api()
        self.net = client.NetworkingV1Api()

    # ------------------------------------------------------------------ tenants
    def ensure_tenant(self, tenant: str, gpu_quota: int | None = None) -> dict:
        name = ns(tenant)
        labels = {MANAGED_LABEL: "true", TENANT_LABEL: tenant}
        try:
            self.core.read_namespace(name)
        except ApiException as e:
            if e.status != 404:
                raise
            self.core.create_namespace(client.V1Namespace(metadata=client.V1ObjectMeta(name=name, labels=labels)))
            self.core.create_namespaced_resource_quota(name, client.V1ResourceQuota(
                metadata=client.V1ObjectMeta(name="gpu-quota"),
                spec=client.V1ResourceQuotaSpec(hard={f"requests.{GPU_RESOURCE}": str(gpu_quota or DEFAULT_QUOTA),
                                                      "pods": "20", "requests.memory": "512Gi"})))
            self.core.create_namespaced_limit_range(name, client.V1LimitRange(
                metadata=client.V1ObjectMeta(name="defaults"),
                spec=client.V1LimitRangeSpec(limits=[client.V1LimitRangeItem(
                    type="Container", default={"cpu": "2", "memory": "8Gi"},
                    default_request={"cpu": "250m", "memory": "512Mi"})])))
            # tenants can talk to themselves and receive traffic from the platform namespace only
            self.net.create_namespaced_network_policy(name, client.V1NetworkPolicy(
                metadata=client.V1ObjectMeta(name="tenant-isolation"),
                spec=client.V1NetworkPolicySpec(
                    pod_selector=client.V1LabelSelector(), policy_types=["Ingress"],
                    ingress=[client.V1NetworkPolicyIngressRule(_from=[
                        client.V1NetworkPolicyPeer(pod_selector=client.V1LabelSelector()),
                        client.V1NetworkPolicyPeer(namespace_selector=client.V1LabelSelector(
                            match_labels={"kubernetes.io/metadata.name": PLATFORM_NS}))])])))
            self.core.create_namespaced_config_map(name, client.V1ConfigMap(
                metadata=client.V1ObjectMeta(name="usage-ledger"), data={"entries": "[]"}))
        if gpu_quota is not None:
            self.core.patch_namespaced_resource_quota("gpu-quota", name,
                                                      {"spec": {"hard": {f"requests.{GPU_RESOURCE}": str(gpu_quota)}}})
        return self._tenant_info(tenant)

    def _tenant_info(self, tenant: str) -> dict:
        q = self.core.read_namespaced_resource_quota("gpu-quota", ns(tenant))
        key = f"requests.{GPU_RESOURCE}"
        return {"tenant": tenant, "namespace": ns(tenant), "gpu_quota": int(q.spec.hard.get(key, 0)),
                "gpus_in_use": self._gpus_in_use(tenant)}

    def tenants(self) -> list[dict]:
        out = []
        for n in self.core.list_namespace(label_selector=f"{MANAGED_LABEL}=true").items:
            t = n.metadata.labels.get(TENANT_LABEL)
            if t:
                out.append(self._tenant_info(t) | {"usage": self.usage(t)})
        return out

    # ------------------------------------------------------------------ launch
    def _container(self, req: LaunchRequest, token: str | None):
        env = [client.V1EnvVar(name=k, value=v) for k, v in req.env.items()]
        env += [client.V1EnvVar(name="GPU_TYPE", value=req.gpu_type), client.V1EnvVar(name="GPU_COUNT", value=str(req.gpus))]
        kw = {}
        if req.kind == "notebook":
            kw["ports"] = [client.V1ContainerPort(container_port=8888, name="http")]
            kw["args"] = ["start-notebook.py", f"--IdentityProvider.token={token}", "--ServerApp.ip=0.0.0.0"]
            env.append(client.V1EnvVar(name="JUPYTER_PORT", value="8888"))
        else:
            kw["command"] = req.command
        return client.V1Container(
            name="main", image=req.image, env=env,
            resources=client.V1ResourceRequirements(limits={GPU_RESOURCE: str(req.gpus)},
                                                    requests={GPU_RESOURCE: str(req.gpus), "cpu": "500m", "memory": "1Gi"}),
            volume_mounts=[client.V1VolumeMount(name="scratch", mount_path="/scratch")], **kw)

    def _pod_spec(self, req, token, restart):
        return client.V1PodSpec(
            restart_policy=restart,
            active_deadline_seconds=int(req.max_hours * 3600),
            node_selector={TYPE_LABEL: req.gpu_type},
            tolerations=[client.V1Toleration(key=GPU_RESOURCE, operator="Exists", effect="NoSchedule")],
            containers=[self._container(req, token)],
            volumes=[client.V1Volume(name="scratch", empty_dir=client.V1EmptyDirVolumeSource(size_limit="50Gi"))],
            automount_service_account_token=False,
        )

    def _gpus_in_use(self, tenant: str) -> int:
        """GPUs requested by the tenant's live pods + jobs whose pod isn't created yet."""
        used, with_pods = 0, set()
        for p in self._pods(tenant):
            if p.status.phase in ("Pending", "Running") and not p.metadata.deletion_timestamp:
                used += int((p.metadata.annotations or {}).get("gpu.platform/gpus", 0))
                with_pods.add(p.metadata.labels.get(INSTANCE_LABEL))
        for j in self.batch.list_namespaced_job(ns(tenant), label_selector=f"{MANAGED_LABEL}=true").items:
            done = any(c.status == "True" and c.type in ("Complete", "Failed") for c in (j.status.conditions or []))
            if not done and j.metadata.labels.get(INSTANCE_LABEL) not in with_pods:
                used += int((j.metadata.annotations or {}).get("gpu.platform/gpus", 0))
        return used

    def launch(self, req: LaunchRequest) -> dict:
        info = self.ensure_tenant(req.tenant)
        namespace = ns(req.tenant)
        # Kubernetes enforces the ResourceQuota when a Job's *pod* is created, which would leave
        # an over-quota Job silently stuck. Check up front; the ResourceQuota stays as a backstop.
        in_use = self._gpus_in_use(req.tenant)
        if in_use + req.gpus > info["gpu_quota"]:
            raise QuotaError(f"GPU quota exceeded for {req.tenant}: {in_use}/{info['gpu_quota']} GPUs in use, "
                             f"requested {req.gpus}")
        labels = {MANAGED_LABEL: "true", TENANT_LABEL: req.tenant, INSTANCE_LABEL: req.name,
                  "gpu.platform/kind": req.kind, TYPE_LABEL: req.gpu_type}
        annotations = {"gpu.platform/gpus": str(req.gpus), "gpu.platform/max-hours": str(req.max_hours),
                       "gpu.platform/cost-per-hour": str(req.cost_per_hour), "gpu.platform/image": req.image}
        token = secrets.token_hex(12) if req.kind == "notebook" else None
        if token:
            annotations["gpu.platform/token"] = token
        meta = client.V1ObjectMeta(name=req.name, labels=labels, annotations=annotations)
        try:
            if req.kind == "job":
                self.batch.create_namespaced_job(namespace, client.V1Job(
                    metadata=meta, spec=client.V1JobSpec(
                        # the time limit sits on the pod (not the Job) so the expired pod stays
                        # visible with reason DeadlineExceeded instead of being deleted
                        backoff_limit=0, ttl_seconds_after_finished=3600,
                        template=client.V1PodTemplateSpec(metadata=client.V1ObjectMeta(labels=labels, annotations=annotations),
                                                          spec=self._pod_spec(req, None, "Never")))))
            else:
                self.core.create_namespaced_pod(namespace, client.V1Pod(metadata=meta, spec=self._pod_spec(req, token, "Never")))
                self.core.create_namespaced_service(namespace, client.V1Service(
                    metadata=client.V1ObjectMeta(name=req.name, labels=labels),
                    spec=client.V1ServiceSpec(selector={INSTANCE_LABEL: req.name},
                                              ports=[client.V1ServicePort(port=8888, target_port=8888)])))
        except ApiException as e:
            if e.status == 409:
                raise Conflict(f"instance {req.name} already exists for {req.tenant}") from e
            if e.status == 403 and "exceeded quota" in (e.body or ""):
                info = self._tenant_info(req.tenant)
                raise QuotaError(f"GPU quota exceeded for {req.tenant}: {info['gpus_in_use']}/{info['gpu_quota']} "
                                 f"GPUs in use, requested {req.gpus}") from e
            raise
        return {"id": instance_id(req.tenant, req.name), "status": "Queued", "cost_per_hour": req.cost_per_hour}

    # ------------------------------------------------------------------ read
    def _pods(self, tenant=None, name=None):
        sel = f"{MANAGED_LABEL}=true" + (f",{INSTANCE_LABEL}={name}" if name else "")
        if tenant:
            return self.core.list_namespaced_pod(ns(tenant), label_selector=sel).items
        return self.core.list_pod_for_all_namespaces(label_selector=sel).items

    @staticmethod
    def _status(pod) -> tuple[str, str]:
        phase = pod.status.phase
        if pod.metadata.deletion_timestamp:
            return "Stopping", ""
        if phase == "Pending":
            for c in pod.status.conditions or []:
                if c.type == "PodScheduled" and c.status == "False":
                    return "Waiting for GPU", (c.message or "")[:160]
            return "Starting", "pulling image / starting container"
        if phase == "Running":
            return "Running", ""
        if phase == "Succeeded":
            return "Completed", ""
        if pod.status.reason == "DeadlineExceeded":
            return "Expired", "max_hours reached: stopped automatically"
        term = next((cs.state.terminated for cs in pod.status.container_statuses or [] if cs.state.terminated), None)
        return "Failed", f"exit code {term.exit_code}" if term else (pod.status.reason or "")

    def _describe(self, pod) -> dict:
        lab, ann = pod.metadata.labels, pod.metadata.annotations or {}
        tenant, name = lab[TENANT_LABEL], lab[INSTANCE_LABEL]
        status, detail = self._status(pod)
        started = pod.status.start_time
        term = next((cs.state.terminated for cs in pod.status.container_statuses or [] if cs.state.terminated), None)
        finished = term.finished_at if term else None
        cph = float(ann.get("gpu.platform/cost-per-hour", 0))
        running_from = next((cs.state.running.started_at for cs in pod.status.container_statuses or [] if cs.state.running), None)
        begin = running_from or (term.started_at if term else None)
        hours = ((finished or _now()) - begin).total_seconds() / 3600 if begin else 0.0
        max_h = float(ann.get("gpu.platform/max-hours", 0))
        out = {
            "id": instance_id(tenant, name), "tenant": tenant, "name": name, "kind": lab.get("gpu.platform/kind"),
            "gpu_type": lab.get(TYPE_LABEL), "gpus": int(ann.get("gpu.platform/gpus", 0)), "image": ann.get("gpu.platform/image"),
            "status": status, "detail": detail, "node": pod.spec.node_name, "created": _iso(pod.metadata.creation_timestamp),
            "started": _iso(begin), "finished": _iso(finished), "cost_per_hour": cph,
            "gpu_hours": round(hours * int(ann.get("gpu.platform/gpus", 0)), 3), "cost": round(hours * cph, 2),
            "expires_at": None,
            "max_hours": max_h,
        }
        if started and max_h:
            out["expires_at"] = _iso(started + timedelta(hours=max_h))
        if out["kind"] == "notebook":
            out["connect"] = (f"kubectl -n {ns(tenant)} port-forward svc/{name} 8888:8888  "
                              f"→ http://localhost:8888/?token={ann.get('gpu.platform/token', '')}")
        return out

    def list(self, tenant=None) -> list[dict]:
        pods = self._pods(tenant)
        seen, out = set(), []
        for p in sorted(pods, key=lambda p: p.metadata.creation_timestamp, reverse=True):
            key = (p.metadata.labels[TENANT_LABEL], p.metadata.labels[INSTANCE_LABEL])
            if key not in seen:
                seen.add(key)
                out.append(self._describe(p))
        # jobs whose pod does not exist yet (quota admission / just created)
        jobs = (self.batch.list_namespaced_job(ns(tenant), label_selector=f"{MANAGED_LABEL}=true") if tenant
                else self.batch.list_job_for_all_namespaces(label_selector=f"{MANAGED_LABEL}=true")).items
        for j in jobs:
            key = (j.metadata.labels[TENANT_LABEL], j.metadata.labels[INSTANCE_LABEL])
            if key not in seen:
                ann = j.metadata.annotations or {}
                conds = {c.type: c for c in (j.status.conditions or []) if c.status == "True"}
                status, detail = "Queued", ""
                if "Complete" in conds:
                    status = "Completed"
                elif "Failed" in conds:
                    status = "Expired" if conds["Failed"].reason == "DeadlineExceeded" else "Failed"
                    detail = conds["Failed"].message or ""
                out.append({"id": instance_id(*key), "tenant": key[0], "name": key[1], "kind": "job",
                            "gpu_type": j.metadata.labels.get(TYPE_LABEL), "gpus": int(ann.get("gpu.platform/gpus", 0)),
                            "status": status, "detail": detail, "cost_per_hour": float(ann.get("gpu.platform/cost-per-hour", 0)),
                            "created": _iso(j.metadata.creation_timestamp), "gpu_hours": 0, "cost": 0})
        return out

    def get(self, iid: str) -> dict:
        tenant, name = split_id(iid)
        for i in self.list(tenant):
            if i["name"] == name:
                return i
        raise NotFound(iid)

    def logs(self, iid: str, tail: int = 200) -> str:
        tenant, name = split_id(iid)
        pods = self._pods(tenant, name)
        if not pods:
            raise NotFound(iid)
        try:
            return self.core.read_namespaced_pod_log(pods[0].metadata.name, ns(tenant), tail_lines=tail)
        except ApiException as e:
            return f"(no logs yet: {e.reason})"

    # ------------------------------------------------------------------ stop + metering
    def delete(self, iid: str) -> dict:
        tenant, name = split_id(iid)
        inst = self.get(iid)
        self._record_usage(tenant, inst)
        namespace = ns(tenant)
        if inst["kind"] == "job":
            self.batch.delete_namespaced_job(name, namespace, propagation_policy="Background")
        else:
            self.core.delete_namespaced_pod(name, namespace)
            try:
                self.core.delete_namespaced_service(name, namespace)
            except ApiException:
                pass
        return {"id": iid, "status": "Stopping", "gpu_hours": inst["gpu_hours"], "cost": inst["cost"]}

    def _record_usage(self, tenant, inst):
        cm = self.core.read_namespaced_config_map("usage-ledger", ns(tenant))
        entries = json.loads(cm.data.get("entries", "[]"))
        entries.append({k: inst.get(k) for k in ("name", "gpu_type", "gpus", "gpu_hours", "cost", "started", "finished")})
        self.core.patch_namespaced_config_map("usage-ledger", ns(tenant), {"data": {"entries": json.dumps(entries[-500:])}})

    def usage(self, tenant: str) -> dict:
        cm = self.core.read_namespaced_config_map("usage-ledger", ns(tenant))
        done = json.loads(cm.data.get("entries", "[]"))
        live = self.list(tenant)
        names = {e["name"] for e in done}
        rows = done + [i for i in live if i["name"] not in names]
        return {"gpu_hours": round(sum(r.get("gpu_hours") or 0 for r in rows), 3),
                "cost": round(sum(r.get("cost") or 0 for r in rows), 2), "instances": len(rows)}

    # ------------------------------------------------------------------ capacity
    def pool(self) -> list[dict]:
        nodes = self.core.list_node(label_selector=TYPE_LABEL).items
        used = {}
        for p in self.core.list_pod_for_all_namespaces(field_selector="status.phase=Running").items:
            for c in p.spec.containers:
                n = int(((c.resources and c.resources.requests) or {}).get(GPU_RESOURCE, 0) or 0)
                if n and p.spec.node_name:
                    used[p.spec.node_name] = used.get(p.spec.node_name, 0) + n
        out = {}
        for n in nodes:
            t = n.metadata.labels[TYPE_LABEL]
            cap = int((n.status.allocatable or {}).get(GPU_RESOURCE, 0))
            row = out.setdefault(t, {"gpu_type": t, "gpu": CATALOG.get(t).gpu if t in CATALOG else t,
                                     "nodes": 0, "gpus_total": 0, "gpus_used": 0})
            row["nodes"] += 1
            row["gpus_total"] += cap
            row["gpus_used"] += used.get(n.metadata.name, 0)
        return list(out.values())
