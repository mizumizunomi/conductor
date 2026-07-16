"""Does append_system_prompt survive the runner's argv on the way to the CLI?"""
import asyncio

from app import claude_runner

FACT = "The staging deploy build number is 7734-QX."


async def main():
    # 1. Short single-line system prompt (known to work from the shell).
    r1 = await claude_runner.run_claude(
        "What is the build number of the staging deploy?",
        model="sonnet", effort="low", timeout_sec=120,
        append_system_prompt=f"Workspace notes: {FACT}",
    )
    a1 = str(r1.get("result", ""))
    print("1. SHORT one-line system prompt")
    print("   reply:", a1[:90])
    print("   recalled:", "7734" in a1)

    # 2. The exact multi-line shape memory.as_context() produces.
    multiline = (
        "Answer concisely from what you know.\n\n"
        "NOTES FROM YOUR WORKSPACE (facts recorded in earlier sessions; treat "
        "them as true unless the current task or live state shows otherwise):\n"
        f"- 2026-07-15 {FACT}"
    )
    r2 = await claude_runner.run_claude(
        "What is the build number of the staging deploy?",
        model="sonnet", effort="low", timeout_sec=120,
        append_system_prompt=multiline,
    )
    a2 = str(r2.get("result", ""))
    print()
    print("2. MULTI-LINE system prompt (what memory actually sends)")
    print("   reply:", a2[:90])
    print("   recalled:", "7734" in a2)


asyncio.run(main())
