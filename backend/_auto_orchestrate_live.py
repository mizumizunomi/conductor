"""Smart auto mode: orchestrator answers simple tasks itself, delegates real
agent work. Both via orchestrate=true (what the UI now sends for no-agent+claude)."""
import json, time, urllib.request
def call(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path)
    if data is not None:
        req.data = json.dumps(data).encode(); req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))
def run(prompt):
    job = call("/api/chat", {"prompt": prompt, "engine":"claude", "load":"low",
                             "orchestrate": True, "visible_console": False})
    for _ in range(90):
        time.sleep(2)
        s = call("/api/runs/"+job["id"])
        if s["status"] in ("done","error"):
            return s
    return None

print("=== simple task to expect DIRECT answer (no agent windows) ===")
s1 = run("What is 15 times 3? Just the number.")
direct1 = (s1.get("result") or {}).get("plan", {}).get("direct")
res1 = str((s1.get("result") or {}).get("result",""))
print("  direct:", direct1, "| reply:", res1[:60].encode("ascii","backslashreplace").decode())

print()
print("=== task needing a reviewer agent to expect DELEGATE ===")
s2 = run("Use the code reviewer agent to review this claim: 'a Python list is thread-safe for append'. Delegate it.")
plan2 = (s2.get("result") or {}).get("plan", {})
direct2 = plan2.get("direct")
steps2 = plan2.get("steps", [])
print("  direct:", direct2, "| steps:", len(steps2), "| agents:", [st.get("agent") for st in steps2])
res2 = str((s2.get("result") or {}).get("result",""))
print("  reply:", res2[:80].encode("ascii","backslashreplace").decode())

print()
ok = direct1 is True and "45" in res1 and direct2 is False and len(steps2) >= 1
print("VERDICT:", "PASS - direct for simple, delegate for agent work" if ok else "CHECK - see above")
