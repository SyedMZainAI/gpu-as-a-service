# GPU-as-a-Service

Kubernetes platform that provisions GPU instances on demand, so clients can train models without managing
infrastructure.

![Terraform](https://img.shields.io/badge/Terraform-AWS-7B42BC?logo=terraform&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-EKS-326CE5?logo=kubernetes&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-images-2496ED?logo=docker&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-EKS%20%C2%B7%20S3%20%C2%B7%20ECR-FF9900?logo=amazonaws&logoColor=white)
![e2e](https://github.com/SyedMZainAI/gpu-as-a-service/actions/workflows/e2e.yml/badge.svg)
![ci](https://github.com/SyedMZainAI/gpu-as-a-service/actions/workflows/ci.yml/badge.svg)

> **About this repository:** the original platform was built and run on **AWS with real GPU nodes** for real
> clients. That code, account setup and client data are confidential, so they are not published here.
>
> This repo is a **public demo re-implementation** of the same architecture. The Terraform targets AWS EKS, and the
> whole platform also runs on a local **kind** cluster where GPUs are **simulated** as a Kubernetes extended
> resource, which is how the tests and recordings below were made, with no GPU bill.

![Demo](docs/demo.gif)

▶️ [Full demo video (MP4)](docs/demo.mp4). Recorded by GitHub Actions against the platform running on a real
Kubernetes cluster (kind), with the Kubernetes backend.

| Training job running on a GPU node, live logs | Second client queued: *"Insufficient nvidia.com/gpu"* |
|---|---|
| ![](docs/dashboard-running.png) | ![](docs/dashboard-waiting.png) |

| Over-quota request rejected | Usage & billing per client |
|---|---|
| ![](docs/dashboard-quota.png) | ![](docs/dashboard-completed.png) |

## What clients get

A client asks for, for example, *"2× A10G for at most 8 hours, run `python train.py`"* through the dashboard or
API, and the platform:

1. **Creates an isolated workspace** for the client the first time: namespace `t-<client>`, a
   **GPU ResourceQuota**, default limits, a **NetworkPolicy** that blocks other tenants, and a usage ledger.
2. **Schedules the workload on the right GPU pool** (node selector + GPU taint toleration +
   `nvidia.com/gpu` limits). Training jobs run to completion; notebooks run until stopped.
3. **Scales GPUs from zero:** if no node has free GPUs the instance shows *Waiting for GPU*, the Cluster
   Autoscaler adds a node, and idle nodes are removed again. Idle GPUs cost nothing.
4. **Stops runaway jobs:** every instance has a hard `max_hours` (`activeDeadlineSeconds`), so nobody pays for a
   forgotten GPU.
5. **Meters usage:** GPU-hours and cost per instance and per client, from the pods' actual run time.

## Architecture

```mermaid
flowchart LR
  C[Client / dashboard] -->|REST API| API[Control plane<br/>Flask API on EKS]
  API -->|namespaces, quotas,<br/>network policies| K8S[(Kubernetes API)]
  API -->|Jobs / notebooks| K8S
  K8S --> SYS[System node group<br/>m6i.large]
  K8S --> T4[GPU pool t4<br/>g4dn.xlarge · 0..N]
  K8S --> A10[GPU pool a10g<br/>g5.12xlarge · 0..N]
  CA[Cluster Autoscaler] -->|scale from 0| T4
  CA --> A10
  DP[NVIDIA device plugin] -.->|nvidia.com/gpu| T4
  DP -.-> A10
  T4 & A10 --> S3[(S3 datasets<br/>& checkpoints)]
  ECR[(ECR images)] --> T4 & A10
```

| Layer | What's in this repo |
|---|---|
| **AWS (Terraform)** | VPC (3 AZs), EKS, system node group, **GPU node groups per GPU type (min 0)** with labels/taints, ASG tags so the autoscaler can **scale from zero**, IRSA role for the autoscaler, S3 (encrypted, lifecycle), ECR, NVIDIA device plugin, Cluster Autoscaler, and the platform's Helm release, in `terraform/` |
| **Kubernetes** | Helm chart `charts/gpu-platform` (Deployment, RBAC, Service, optional ALB Ingress, API-key Secret). Per-tenant objects are created at runtime by the API |
| **Control plane** | `api/`: REST API + dashboard; validation, GPU catalog & pricing, Kubernetes backend, usage metering |
| **Images** | `Dockerfile` (API, non-root, read-only FS), `examples/` training image |

## Run it locally (kind, simulated GPUs)

Needs Docker, [kind](https://kind.sigs.k8s.io), kubectl and Helm.

```bash
./scripts/kind-up.sh
kubectl -n gpu-platform port-forward svc/gpu-platform 8080:80
# open http://localhost:8080
```

`scripts/fake-gpus.sh` advertises `nvidia.com/gpu` on the kind workers (4× "A10G", 1× "T4"), so the
scheduler, quotas and the platform behave exactly as on GPU nodes. The containers just don't see a real GPU.

No Kubernetes at all? `BACKEND=sim python -m api.server` runs the same API and dashboard on an in-memory
simulator.

## Deploy on AWS

```bash
cd terraform
terraform init
terraform apply -var-file=envs/dev.tfvars        # dev: one T4 spot pool, scales 0..2
aws eks update-kubeconfig --name gpuaas-dev --region us-east-1
```

Then push the API image to the ECR repo from the outputs and set `platform_image`. `envs/prod.tfvars` adds A10G
and A100 pools. GPU pools start at **0 nodes**, so an idle platform only pays for the EKS control plane, two small
system nodes and the NAT gateway.

> ⚠️ Running `terraform apply` creates billable AWS resources. CI only runs `fmt`, `init` and `validate`.

## API

| Method | Endpoint | |
|---|---|---|
| `POST` | `/api/v1/instances` | launch: `{tenant, name, kind: job\|notebook, gpu_type, gpus, image, command, max_hours, env}` |
| `GET` | `/api/v1/instances?tenant=` | list with status, node, GPU-hours, cost, expiry |
| `GET` | `/api/v1/instances/{id}/logs` | container logs |
| `DELETE` | `/api/v1/instances/{id}` | stop (usage recorded) |
| `PUT` | `/api/v1/tenants/{tenant}` | create client / set `gpu_quota` |
| `GET` | `/api/v1/tenants/{tenant}/usage` | GPU-hours and cost |
| `GET` | `/api/v1/pool` | GPUs per type: total / in use |
| `GET` | `/api/v1/catalog` | GPU types, AWS instance, price per GPU-hour |

Errors: `400` validation, `403` **GPU quota exceeded** (enforced by the Kubernetes ResourceQuota), `404`, `409`
name taken. Set `apiKey` in the Helm values to require an `X-API-Key` header.

```bash
curl -X POST localhost:8080/api/v1/instances -H 'Content-Type: application/json' -d '{
  "tenant": "acme-ai", "name": "bert-finetune", "kind": "job", "gpu_type": "a10g", "gpus": 2,
  "image": "gpuaas/example-trainer:dev", "command": "python train.py --epochs 8", "max_hours": 4}'
```

## Tests

| Suite | Runs on | Covers |
|---|---|---|
| `tests/test_unit.py` | every push | validation, pricing, quota, scheduling, waiting for GPU, stop + metering, API key (simulator) |
| `tests/test_e2e_kind.py` | every push, **real Kubernetes** (kind) | job runs to completion on the right GPU node with the right `nvidia.com/gpu` limit; tenant namespace, quota and network policy exist; **quota rejection** by Kubernetes; **Waiting for GPU** until GPUs free up; **max_hours** expiry; usage metering |
| CI `terraform` / `helm` | every push | `terraform fmt`, `init`, `validate`; `helm lint` + `template` |

## Project structure

```
├── terraform/            VPC, EKS, GPU node groups (scale from 0), autoscaler, device plugin, S3, ECR, Helm release
├── charts/gpu-platform/  Helm chart for the control plane
├── api/                  REST API + dashboard (Kubernetes backend + in-memory simulator)
├── examples/             example training image
├── k8s/kind/             local cluster config (GPU node labels + taints)
├── scripts/              kind-up.sh, fake-gpus.sh, capture.py
└── tests/                unit + end-to-end (kind)
```

## License

MIT
