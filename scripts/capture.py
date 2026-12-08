"""Records the README demo from the dashboard running on the kind cluster (used by the e2e workflow)."""
from pathlib import Path

from playwright.sync_api import sync_playwright

DOCS = Path(__file__).resolve().parents[1] / "docs"
URL = "http://localhost:8080"


def shot(page, name):
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(300)
    page.screenshot(path=str(DOCS / name), full_page=True)


def pick(page, value):
    page.click(f"label:has(input[value={value}])")


with sync_playwright() as p:
    DOCS.mkdir(exist_ok=True)
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1440, "height": 1000}, record_video_dir=str(DOCS / "_v"),
                        record_video_size={"width": 1440, "height": 1000})
    page = ctx.new_page()
    page.goto(URL)
    page.wait_for_timeout(1500)
    page.select_option("#tenant", "acme-ai")
    page.wait_for_timeout(800)
    # 1) training job on 2x A10G
    page.fill("[name=name]", "bert-finetune")
    pick(page, "a10g")
    page.fill("[name=gpus]", "2")
    page.fill("[name=command]", "python train.py --epochs 12 --seconds-per-epoch 2")
    page.wait_for_timeout(600)
    page.click("button[type=submit]")
    page.wait_for_timeout(2500)
    # 2) eval job on a T4
    page.fill("[name=name]", "eval-t4")
    pick(page, "t4")
    page.fill("[name=gpus]", "1")
    page.fill("[name=command]", "python train.py --epochs 40 --seconds-per-epoch 2")
    page.click("button[type=submit]")
    page.wait_for_timeout(2500)
    # 3) over quota -> rejected by Kubernetes ResourceQuota
    page.fill("[name=name]", "too-big")
    pick(page, "a10g")
    page.fill("[name=gpus]", "4")
    page.click("button[type=submit]")
    page.wait_for_timeout(3000)
    shot(page, "dashboard-quota.png")
    # 4) wait until running, open logs
    page.wait_for_function("document.body.innerText.includes('Running')", timeout=120000)
    page.wait_for_timeout(6000)
    page.click('[data-logs="acme-ai--bert-finetune"]')
    page.wait_for_timeout(8000)
    shot(page, "dashboard-running.png")
    # 5) a second client fills the pool -> waiting for GPU
    page.select_option("#tenant", "globex-research")
    page.wait_for_timeout(1500)
    page.fill("[name=name]", "llm-eval")
    pick(page, "t4")
    page.fill("[name=gpus]", "1")
    page.click("button[type=submit]")
    page.wait_for_timeout(6000)
    shot(page, "dashboard-waiting.png")
    page.select_option("#tenant", "acme-ai")
    page.wait_for_timeout(20000)
    shot(page, "dashboard-completed.png")
    ctx.close()
    b.close()
    vid = next((DOCS / "_v").glob("*.webm"))
    vid.rename(DOCS / "demo.webm")
    (DOCS / "_v").rmdir()
