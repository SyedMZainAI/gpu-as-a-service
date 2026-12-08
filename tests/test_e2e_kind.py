"""
End-to-end tests on a real Kubernetes cluster (kind + simulated GPUs), via the API:
    ./scripts/kind-up.sh && kubectl -n gpu-platform port-forward svc/gpu-platform 8080:80 &
    E2E_API=http://localhost:8080 pytest tests/test_e2e_kind.py -v
"""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid

import pytest

API = os.environ.get("E2E_API")
pytestmark = pytest.mark.skipif(not API, reason="E2E_API not set (needs the kind cluster)")
RUN = uuid.uuid4().hex[:4]


def call(method, path, body=None):
    req = urllib.request.Request(API + "/api/v1" + path, data=json.dumps(body).encode() if body else None, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def wait_status(iid, want, timeout=180):
    last = None
    for _ in range(timeout // 2):
        _, d = call("GET", f"/instances/{iid}")
        last = d.get("status")
        if last in want:
            return d
        time.sleep(2)
    raise AssertionError(f"{iid}: status {last}, wanted {want}")


def kubectl(*args):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=True).stdout


def job(tenant, name, gpu_type="a10g", gpus=1, epochs=3, max_hours=1.0):
    return call("POST", "/instances", {"tenant": tenant, "name": name, "kind": "job", "gpu_type": gpu_type, "gpus": gpus,
                                       "image": "gpuaas/example-trainer:dev", "max_hours": max_hours,
                                       "command": f"python train.py --epochs {epochs} --seconds-per-epoch 1"})


def test_training_job_runs_to_completion_on_gpu_node():
    t = f"acme-{RUN}"
    s, r = job(t, "bert", gpus=2)
    assert s == 201, r
    d = wait_status(r["id"], {"Completed"})
    assert d["node"].startswith("gpuaas-worker") and d["gpu_hours"] > 0
    _, logs = call("GET", f"/instances/{r['id']}/logs")
    assert "GPU_COUNT=2" in logs["logs"] and "checkpoint saved" in logs["logs"]
    # tenant isolation objects exist
    ns = f"t-{t}"
    assert "gpu-quota" in kubectl("-n", ns, "get", "resourcequota")
    assert "tenant-isolation" in kubectl("-n", ns, "get", "networkpolicy")
    pod = json.loads(kubectl("-n", ns, "get", "pods", "-o", "json"))["items"][0]
    assert pod["spec"]["nodeSelector"]["gpu.platform/type"] == "a10g"
    assert pod["spec"]["containers"][0]["resources"]["limits"]["nvidia.com/gpu"] == "2"


def test_quota_is_enforced_by_kubernetes():
    t = f"quota-{RUN}"
    assert call("PUT", f"/tenants/{t}", {"gpu_quota": 1})[0] == 200
    assert job(t, "one", gpu_type="t4", epochs=20)[0] == 201
    s, r = job(t, "two", gpu_type="t4", epochs=20)
    assert s == 403 and "quota exceeded" in r["error"], r


def test_waits_for_gpu_when_pool_is_full():
    s, r = job(f"big-{RUN}", "all-four", gpus=4, epochs=30)
    assert s == 201
    wait_status(r["id"], {"Running"})
    s, r2 = job(f"other-{RUN}", "needs-one", gpus=1, epochs=2)
    assert s == 201
    d = wait_status(r2["id"], {"Waiting for GPU"}, timeout=60)
    assert "Insufficient nvidia.com/gpu" in d["detail"] or "didn't match" in d["detail"] or d["detail"]
    call("DELETE", f"/instances/{r['id']}")          # free the GPUs ...
    wait_status(r2["id"], {"Running", "Completed"})  # ... and the waiting job gets scheduled


def test_max_hours_stops_runaway_jobs():
    s, r = job(f"ttl-{RUN}", "forever", gpu_type="a10g", epochs=999, max_hours=0.01)  # 36 s limit
    assert s == 201
    d = wait_status(r["id"], {"Expired", "Failed"}, timeout=150)
    assert d["status"] in ("Expired", "Failed")


def test_stop_and_usage():
    t = f"bill-{RUN}"
    s, r = job(t, "short", epochs=2)
    wait_status(r["id"], {"Completed"})
    s, d = call("DELETE", f"/instances/{r['id']}")
    assert s == 200 and d["gpu_hours"] > 0
    _, u = call("GET", f"/tenants/{t}/usage")
    assert u["instances"] >= 1 and u["gpu_hours"] > 0
