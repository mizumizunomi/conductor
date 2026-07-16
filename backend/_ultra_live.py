"""Live check: does Ultracode actually fan independent steps out in parallel
and run a verification pass, while every other load level stays sequential
with no extra verify step (Phase 4, PLAN.md)?

Uses fact-checker (codex) and poet (claude) so the parallel wave crosses
engines - the strongest version of the claim.
"""
import json
import time
import urllib.request


def call(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path, method=method)
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))


def run_orchestrate(load):
    # Explicitly require delegation to TWO named agents so the orchestrator's
    # smart auto path (answer-directly-vs-delegate, added 2026-07-16) picks
    # delegation, exercising the fan-out DAG this test checks.
    task = (
        "Delegate to your agents, do NOT answer yourself. Two independent things: "
        "(1) have the fact-checker agent verify whether 97 is a prime number, and "
        "(2) have the poet agent write a two-line poem about the moon. "
        "They do not depend on each other."
    )
    job = call("/api/chat", {
        "prompt": task, "engine": "claude", "load": load, "orchestrate": True,
    })
    for _ in range(120):
        time.sleep(2)
        s = call("/api/runs/" + job["id"])
        if s["status"] in ("done", "error"):
            return s
    raise TimeoutError(f"run did not finish (load={load})")


print("=== Ultracode: expect a parallel wave + a verification step ===")
ultra = run_orchestrate("ultracode")
ultra_parallel = any("параллельно" in l for l in ultra["logs"])
ultra_verify = any(st["name"] == "верификация" for st in ultra["steps"])
print("  status:", ultra["status"])
print("  ran parallel wave:", ultra_parallel)
print("  ran verification :", ultra_verify)

print()
print("=== High (non-Ultracode): expect NEITHER, same DAG ===")
high = run_orchestrate("high")
high_parallel = any("параллельно" in l for l in high["logs"])
high_verify = any(st["name"] == "верификация" for st in high["steps"])
print("  status:", high["status"])
print("  ran parallel wave (must be False):", high_parallel)
print("  ran verification  (must be False):", high_verify)

print()
ok = (
    ultra["status"] == "done" and ultra_parallel and ultra_verify
    and high["status"] == "done" and not high_parallel and not high_verify
)
print("VERDICT:", "PASS - Ultracode fans out + verifies, other levels stay sequential"
      if ok else "FAIL - see flags above")
