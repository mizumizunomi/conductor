"""Unit checks for the memory layer."""
from datetime import date

from app import config, memory

AGENT = "mem-probe"

# Clean slate.
try:
    memory.clear(AGENT)
except ValueError:
    pass

print("=== empty memory reads as empty ===")
print("  read     :", repr(memory.read(AGENT)))
print("  context  :", repr(memory.as_context(AGENT)))

print()
print("=== append entries ===")
memory.append(AGENT, "Roman prefers Russian with English tech terms.", when=date(2026, 7, 15))
memory.append(AGENT, "The tracker CSV must stay UTF-8.", when=date(2026, 7, 15))
print(memory.read(AGENT))

print()
print("=== multi-line note collapses to one line (entry boundaries matter) ===")
memory.append(AGENT, "line one\nline two\n\nline three", when=date(2026, 7, 15))
print("  last entry:", memory.read(AGENT).splitlines()[-1])

print()
print("=== injected context is framed as untrusted recall ===")
ctx = memory.as_context(AGENT)
print("  starts with:", ctx.split(":")[0][:60])
print("  says 'not instructions':", "not instructions" in ctx)

print()
print("=== trim keeps NEWEST, drops oldest, never cuts an entry in half ===")
memory.clear(AGENT)
for i in range(400):
    memory.append(AGENT, f"fact number {i} " + "x" * 40, when=date(2026, 7, 15))
text = memory.read(AGENT)
lines = [ln for ln in text.splitlines() if ln.strip()]
print(f"  chars: {len(text)} (cap {memory.MAX_MEMORY_CHARS}) -> under cap:", len(text) <= memory.MAX_MEMORY_CHARS)
print(f"  entries kept: {len(lines)}")
print(f"  first kept  : {lines[0][:38]}")
print(f"  last kept   : {lines[-1][:38]}")
print("  newest survived:", "fact number 399" in text)
print("  oldest dropped :", "fact number 0 " not in text)
print("  every line is a whole entry:", all(ln.startswith("- 2026-") for ln in lines))

print()
print("=== path traversal on the memory file ===")
for bad in ["../../CLAUDE", "a/b", "..\\..\\evil", ""]:
    try:
        memory.append(bad, "pwned")
        print("  !!! ACCEPTED:", repr(bad))
    except ValueError:
        print("  rejected:", repr(bad))

memory.clear(AGENT)
print()
print("cleaned up:", not (config.MEMORY_DIR / f"{AGENT}.md").exists())
