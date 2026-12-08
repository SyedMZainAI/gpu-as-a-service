"""
GPU-as-a-Service control-plane API + dashboard.

    BACKEND=sim python -m api.server          # simulated cluster, no Kubernetes needed
    python -m api.server                      # uses ~/.kube/config or in-cluster service account
"""
from __future__ import annotations

import os
from functools import wraps

from flask import Flask, jsonify, render_template, request

from .catalog import CATALOG, KINDS, catalog_json
from .errors import Conflict, NotFound, QuotaError
from .models import NAME_RX, LaunchRequest, ValidationError

API_KEY = os.environ.get("PLATFORM_API_KEY", "")


def make_backend():
    if os.environ.get("BACKEND", "kubernetes") == "sim":
        from .sim_backend import SimBackend
        return SimBackend()
    from .k8s_backend import K8sBackend
    return K8sBackend()


def create_app(backend=None) -> Flask:
    app = Flask(__name__)
    app.json.sort_keys = False
    be = backend or make_backend()

    def auth(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if API_KEY and request.headers.get("X-API-Key") != API_KEY:
                return jsonify(error="missing or invalid X-API-Key"), 401
            return fn(*a, **kw)
        return wrapper

    @app.errorhandler(ValidationError)
    def _bad(e):
        return jsonify(error=str(e)), 400

    @app.errorhandler(QuotaError)
    def _quota(e):
        return jsonify(error=str(e)), 403

    @app.errorhandler(NotFound)
    def _nf(e):
        return jsonify(error=f"not found: {e}"), 404

    @app.errorhandler(Conflict)
    def _conf(e):
        return jsonify(error=str(e)), 409

    @app.get("/")
    def dashboard():
        return render_template("index.html", catalog=catalog_json(), kinds=KINDS, backend=be.name)

    @app.get("/healthz")
    def health():
        return jsonify(status="ok", backend=be.name)

    @app.get("/api/v1/catalog")
    @auth
    def catalog():
        return jsonify(gpu_types=catalog_json(), kinds=KINDS)

    @app.get("/api/v1/pool")
    @auth
    def pool():
        return jsonify(pool=be.pool())

    @app.get("/api/v1/tenants")
    @auth
    def tenants():
        return jsonify(tenants=be.tenants())

    @app.put("/api/v1/tenants/<tenant>")
    @auth
    def put_tenant(tenant):
        if not NAME_RX.match(tenant):
            raise ValidationError("bad tenant name")
        q = (request.get_json(silent=True) or {}).get("gpu_quota")
        if q is not None and not (isinstance(q, int) and 0 <= q <= 512):
            raise ValidationError("gpu_quota must be an integer 0-512")
        return jsonify(be.ensure_tenant(tenant, q))

    @app.get("/api/v1/instances")
    @auth
    def list_instances():
        return jsonify(instances=be.list(request.args.get("tenant") or None))

    @app.post("/api/v1/instances")
    @auth
    def launch():
        req = LaunchRequest.parse(request.get_json(silent=True) or {})
        return jsonify(be.launch(req)), 201

    @app.get("/api/v1/instances/<iid>")
    @auth
    def get_instance(iid):
        return jsonify(be.get(iid))

    @app.get("/api/v1/instances/<iid>/logs")
    @auth
    def logs(iid):
        return jsonify(id=iid, logs=be.logs(iid, int(request.args.get("tail", 200))))

    @app.delete("/api/v1/instances/<iid>")
    @auth
    def stop(iid):
        return jsonify(be.delete(iid))

    @app.get("/api/v1/tenants/<tenant>/usage")
    @auth
    def usage(tenant):
        return jsonify(tenant=tenant, **be.usage(tenant))

    app.config["BACKEND"] = be
    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), threaded=True)
