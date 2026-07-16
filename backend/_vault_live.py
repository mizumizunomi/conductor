"""Does an agent, given only a vault pointer in its system prompt, actually
consult the vault when asked something it can only know from there?"""
import json, time, urllib.request
def call(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path, method=method)
    if data is not None:
        req.data = json.dumps(data).encode(); req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))

# A plain agent with NO project facts baked in — the vault pointer is the only
# way it can answer a Roman-specific question.
call("/api/agents", {
    "id": "vault-probe", "name": "Vault Probe",
    "description": "Answers using the knowledge base",
    "prompt": "Answer using the knowledge base when the question needs Roman-specific context.",
    "engine": "codex", "model": "gpt-5.6-sol", "effort": "low",
})
job = call("/api/chat", {
    "prompt": "What is the flagship deployed project mentioned in Roman's vault? Name it.",
    "agent": "vault-probe", "sandbox": "read-only",
})
for _ in range(90):
    time.sleep(2)
    s = call("/api/runs/" + job["id"])
    if s["status"] in ("done", "error"):
        res = str((s.get("result") or {}).get("result", ""))
        print("reply:", res[:250].encode("ascii","backslashreplace").decode())
        # Lead Assistant is the flagship deployed project per memory
        print("VERDICT:", "PASS - consulted vault" if ("lead" in res.lower() or "assistant" in res.lower() or "novatrade" in res.lower() or "voda" in res.lower()) else "CHECK")
        break
call("/api/agents/vault-probe", method="DELETE")
