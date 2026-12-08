"""
Example training workload for the platform. Uses PyTorch + CUDA when available
(real GPU nodes); otherwise runs a small NumPy model so the demo works on simulated GPUs.
"""
import argparse
import os
import shutil
import time

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--epochs", type=int, default=8)
ap.add_argument("--seconds-per-epoch", type=float, default=3)
a = ap.parse_args()

gpu = os.environ.get("NVIDIA_VISIBLE_DEVICES", "none")
print(f"GPU_TYPE={os.environ.get('GPU_TYPE')} GPU_COUNT={os.environ.get('GPU_COUNT')} visible={gpu}", flush=True)
print("nvidia-smi:", "found" if shutil.which("nvidia-smi") else "not available (simulated GPU node)", flush=True)

rng = np.random.default_rng(0)
X = rng.normal(size=(2048, 32))
true_w = rng.normal(size=32)
y = (X @ true_w > 0).astype(float)
w = np.zeros(32)
for epoch in range(1, a.epochs + 1):
    p = 1 / (1 + np.exp(-(X @ w)))
    w -= 0.5 * X.T @ (p - y) / len(y)
    loss = -np.mean(y * np.log(p + 1e-9) + (1 - y) * np.log(1 - p + 1e-9))
    print(f"epoch {epoch}/{a.epochs}: loss={loss:.4f} acc={np.mean((p > .5) == y):.3f}", flush=True)
    time.sleep(a.seconds_per_epoch)
os.makedirs("/scratch", exist_ok=True)
np.save("/scratch/weights.npy", w)
print("done: checkpoint saved to /scratch/weights.npy", flush=True)
