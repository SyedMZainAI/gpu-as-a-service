"""Unit tests: API + validation + simulated cluster (no Kubernetes needed)."""
import time

import pytest

from api.models import LaunchRequest, ValidationError
from api.server import create_app
from api.sim_backend import SimBackend


@pytest.fixture()
def client():
    be = SimBackend(pool={"t4": [1], "a10g": [4]}, start_delay=0.2)
    app = create_app(be)
    app.config["TESTING"] = True
    return app.test_client()


def launch(c, **kw):
    body = {"tenant": "acme", "name": "run1", "kind": "job", "gpu_type": "a10g", "gpus": 1,
            "command": "python train.py --epochs 2", "max_hours": 1} | kw
    return c.post("/api/v1/instances", json=body)


def test_validation_rejects_bad_requests():
    with pytest.raises(ValidationError):
        LaunchRequest.parse({"tenant": "Bad Tenant!", "gpu_type": "h100", "gpus": 0})
    with pytest.raises(ValidationError, match="1-1 for t4"):
        LaunchRequest.parse({"tenant": "a", "gpu_type": "t4", "gpus": 2, "command": "x"})
    with pytest.raises(ValidationError, match="needs a command"):
        LaunchRequest.parse({"tenant": "a", "kind": "job"})


def test_cost_per_hour():
    r = LaunchRequest.parse({"tenant": "a", "gpu_type": "a10g", "gpus": 2, "command": "x"})
    assert r.cost_per_hour == 2.84


def test_launch_run_complete(client):
    assert launch(client).status_code == 201
    time.sleep(0.4)
    i = client.get("/api/v1/instances/acme--run1").get_json()
    assert i["status"] == "Running" and i["node"]
    assert "container started" in client.get("/api/v1/instances/acme--run1/logs").get_json()["logs"]


def test_quota_enforced(client):
    assert client.put("/api/v1/tenants/acme", json={"gpu_quota": 2}).status_code == 200
    assert launch(client, gpus=2).status_code == 201
    r = launch(client, name="run2", gpus=1)
    assert r.status_code == 403 and "quota exceeded" in r.get_json()["error"]


def test_waits_for_gpu_when_pool_is_full(client):
    launch(client, tenant="a", name="x", gpu_type="t4")
    launch(client, tenant="b", name="y", gpu_type="t4")
    time.sleep(0.7)
    assert client.get("/api/v1/instances/b--y").get_json()["status"] == "Waiting for GPU"


def test_duplicate_name_conflicts(client):
    launch(client)
    assert launch(client).status_code == 409


def test_stop_records_usage(client):
    launch(client)
    time.sleep(0.5)
    r = client.delete("/api/v1/instances/acme--run1").get_json()
    assert r["status"] == "Stopping"
    u = client.get("/api/v1/tenants/acme/usage").get_json()
    assert u["instances"] == 1 and u["gpu_hours"] >= 0
    assert client.get("/api/v1/instances/acme--run1").status_code == 404


def test_pool_and_dashboard(client):
    launch(client, gpus=2)
    time.sleep(0.3)
    pool = {p["gpu_type"]: p for p in client.get("/api/v1/pool").get_json()["pool"]}
    assert pool["a10g"]["gpus_total"] == 4 and pool["a10g"]["gpus_used"] == 2
    assert b"GPU-as-a-Service" in client.get("/").data


def test_api_key(monkeypatch):
    import api.server as srv
    monkeypatch.setattr(srv, "API_KEY", "secret")
    c = create_app(SimBackend()).test_client()
    assert c.get("/api/v1/pool").status_code == 401
    assert c.get("/api/v1/pool", headers={"X-API-Key": "secret"}).status_code == 200
