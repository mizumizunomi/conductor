"""THE test: does Claude-orchestrator delegate real file-writing to the Codex
executor? Ask (in auto/orchestrate mode) to create a file — only a codex agent
with workspace-write can do it."""
import json, time, urllib.request, os
def call(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path)
    if data is not None:
        req.data = json.dumps(data).encode(); req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))

target = r"C:\AI Automation Workbench\projects\conductor\backend\_codex_wrote.txt"
if os.path.exists(target): os.remove(target)

# Orchestrate mode, working dir = conductor backend. Ask to write a file.
job = call("/api/chat", {
    "prompt": "Use the code-executor agent to create a file named _codex_wrote.txt containing exactly: DELEGATED_WRITE_OK. Delegate this to the executor.",
    "engine": "claude", "load": "low", "orchestrate": True,
    "cwd": r"C:\AI Automation Workbench\projects\conductor\backend",
    "visible_console": False,
})
for _ in range(120):
    time.sleep(2)
    s = call("/api/runs/"+job["id"])
    if s["status"] in ("done","error"):
        plan = (s.get("result") or {}).get("plan", {})
        print("direct:", plan.get("direct"), "| steps:", [st.get("agent") for st in plan.get("steps",[])])
        break

time.sleep(1)
wrote = os.path.exists(target)
content = open(target).read().strip() if wrote else ""
print("file created:", wrote, "| content:", content)
print("VERDICT:", "PASS - Claude delegated a real file-write to Codex" if wrote and "DELEGATED_WRITE_OK" in content else "CHECK")
if wrote: os.remove(target)
