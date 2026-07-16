"""Live check: do two independent /api/chat calls run concurrently, or queue
behind each other one at a time (Phase 6, PLAN.md)?

Before the worker-pool change, jobs.py ran a single background worker draining
one asyncio.Queue, so run B always waited for run A to fully finish even
though they share nothing. This asserts the fix: both runs should start
within a couple seconds of each other, not stagger by however long run A
takes.
"""
import json
import threading
import time
import urllib.request


def call(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path, method=method)
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))


results = {}


def send_and_track(label, prompt):
    job = call("/api/chat", {"prompt": prompt, "engine": "claude", "load": "low"})
    started_at = None
    for _ in range(60):
        time.sleep(1)
        s = call("/api/runs/" + job["id"])
        if s.get("started_at") and started_at is None:
            started_at = s["started_at"]
        if s["status"] in ("done", "error"):
            results[label] = {"started_at": started_at, "status": s["status"]}
            return
    results[label] = {"started_at": started_at, "status": "timeout"}


t0 = time.time()
threads = [
    threading.Thread(target=send_and_track, args=("A", "Reply with exactly: CONCURRENCY_TEST_A")),
    threading.Thread(target=send_and_track, args=("B", "Reply with exactly: CONCURRENCY_TEST_B")),
]
for t in threads:
    t.start()
for t in threads:
    t.join()

a_start = results["A"]["started_at"] - t0
b_start = results["B"]["started_at"] - t0
gap = abs(a_start - b_start)
print(f"A started at +{a_start:.2f}s (status {results['A']['status']})")
print(f"B started at +{b_start:.2f}s (status {results['B']['status']})")
print(f"gap between starts: {gap:.2f}s")
ok = gap < 3 and results["A"]["status"] == "done" and results["B"]["status"] == "done"
print("VERDICT:", "PASS - ran concurrently" if ok else "FAIL - see gap/status above")
