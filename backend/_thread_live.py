"""Core test: does an agent in a thread SEE the previous turn? Ask it to recall
a fact stated ONLY in an earlier message of the same conversation."""
import json, time, urllib.request
def call(path, data=None, method=None):
    req = urllib.request.Request("http://127.0.0.1:8787" + path, method=method)
    if data is not None:
        req.data = json.dumps(data).encode(); req.add_header("Content-Type", "application/json")
    return json.load(urllib.request.urlopen(req, timeout=25))

def ask(prompt, conv_id):
    job = call("/api/chat", {"prompt": prompt, "engine": "claude", "load": "low", "conversation_id": conv_id})
    for _ in range(60):
        time.sleep(2)
        s = call("/api/runs/" + job["id"])
        if s["status"] in ("done", "error"):
            return str((s.get("result") or {}).get("result", ""))
    return "(timeout)"

# 1. Create a thread
conv = call("/api/conversations", {"title": "Новый чат"})
cid = conv["id"]
print("thread:", cid)

# 2. First turn: tell it a fact
print("\n=== turn 1: state a fact ===")
r1 = ask("Remember this: my favorite number is 4242. Just acknowledge.", cid)
print("  A:", r1[:90].encode("ascii","backslashreplace").decode())

# 3. Second turn (separate run): ask it to recall — only thread context can carry it
print("\n=== turn 2: recall it (separate run) ===")
r2 = ask("What is my favorite number? Just the number.", cid)
print("  A:", r2[:90].encode("ascii","backslashreplace").decode())
print()
print("VERDICT:", "PASS - thread context carried the fact" if "4242" in r2 else "FAIL - agent did not see prior turn")

# 4. Verify conversation listing + transcript
convs = call("/api/conversations")["conversations"]
mine = [c for c in convs if c["id"] == cid][0]
print(f"\nthread in list: title='{mine['title']}', runs={mine['runs']}")
runs = call("/api/conversations/" + cid)["runs"]
print("transcript runs (oldest first):", len(runs))

# cleanup
call("/api/conversations/" + cid, method="DELETE")
print("cleaned up:", cid not in [c["id"] for c in call("/api/conversations")["conversations"]])
