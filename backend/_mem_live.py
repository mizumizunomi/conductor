"""Live check: does an agent actually remember across separate runs?"""
import json
import time
import urllib.request


def call(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path, method=method)
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))


def ask(prompt, agent):
    job = call("/api/chat", {"prompt": prompt, "agent": agent})
    for _ in range(120):
        time.sleep(2)
        s = call("/api/runs/" + job["id"])
        if s["status"] in ("done", "error"):
            return str((s.get("result") or {}).get("result", ""))
    return "(timeout)"


# A plain agent with no facts baked into its prompt — anything it knows must
# come from memory.
call("/api/agents", {
    "id": "rememberer", "name": "Rememberer",
    "description": "Answers from what it remembers",
    "prompt": "Answer concisely from what you know. If you do not know, say you do not know.",
    "engine": "claude", "model": "sonnet", "effort": "low",
})

# The fact must be one the agent CANNOT know from the repo, the vault, or the
# world — otherwise a correct answer proves nothing about memory. An arbitrary
# build number is unguessable and unrelated to any injection pattern.
Q = "What is the build number of the staging deploy?"
FACT = "The staging deploy build number is 7734-QX."

print("=== run 1: ask BEFORE anything is remembered (must NOT know) ===")
before = ask(Q, "rememberer")
print("  A:", before[:110])
print("  clean baseline:", "7734" not in before)

print()
print("=== teach it the fact ===")
r = call("/api/agents/rememberer/memory", {"note": FACT})
print("  memory now:", r["memory"])

print()
print("=== run 2: SAME question, separate process, after remembering ===")
answer = ask(Q, "rememberer")
print("  A:", answer[:140])
print()
recalled = "7734" in answer
clean = "7734" not in before
print("  VERDICT:", "PASS - memory crossed runs" if (recalled and clean) else
      "FAIL - did not recall" if clean else "INVALID - agent knew it already")

# Clean up: deleting the agent must drop its memory too.
call("/api/agents/rememberer", method="DELETE")
left = call("/api/agents")["agents"]
print()
print("  agent deleted:", not any(a["id"] == "rememberer" for a in left))
