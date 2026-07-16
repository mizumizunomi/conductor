"""Live check: does an agent actually run IN the chosen workspace folder?
Ask it to name a file unique to that folder — it can only know if cwd took."""
import json, time, urllib.request

def call(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path)
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))

# conductor/ has a PLAN.md at its root; the Workbench root does not.
job = call("/api/chat", {
    "prompt": "List the markdown files in your current directory. Just filenames.",
    "engine": "codex", "load": "low", "sandbox": "read-only",
    "cwd": "C:/AI Automation Workbench/projects/conductor",
})
for _ in range(60):
    time.sleep(2)
    s = call("/api/runs/" + job["id"])
    if s["status"] in ("done", "error"):
        res = str((s.get("result") or {}).get("result", ""))
        print("status:", s["status"])
        print("reply:", res[:300].encode("ascii","backslashreplace").decode())
        print()
        print("VERDICT:", "PASS - agent saw PLAN.md in conductor/" if "PLAN" in res else "CHECK - PLAN.md not mentioned")
        break
