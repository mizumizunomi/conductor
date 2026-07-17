"""Orchestration — turn one sentence into a plan, run it, synthesize an answer.

The flow is three stages:

1. **Plan.** The orchestrator engine sees the task and the agent roster, and
   returns a JSON plan: which agent handles which step. It picks from the roster
   only — it cannot invent an agent.
2. **Execute.** Each step runs as a normal agent turn through `engines.run`, the
   same path a hand-driven chat turn takes. Steps run in order; a later step can
   read earlier results.
3. **Synthesize.** The orchestrator folds the step results into one answer.

Structured output note (verified 2026-07-15): Claude's `--json-schema` flag is
broken in this environment — it exits 0 having written nothing at all, which is
worse than hanging because it reads as success. Codex's `--output-schema` does
work. Rather than split the code path by engine, both are asked for plain JSON in
the prompt and validated here. That fallback is also what the Workbench's
claude-review skill settled on for the same reason.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable, Optional

from . import agents, config, engines
from .procio import EventSink, ProcessCancelled

# The orchestrator decides one of two things per task: answer it directly, or
# delegate to one or more specialist agents. Delegation produces a small, flat
# plan; each step names an agent, carries its own `id`, and lists the step ids
# it depends on (`depends_on`) so independent steps can run concurrently and,
# when delegated, each opens as its own visible agent window.
_PLAN_INSTRUCTIONS = """You are an orchestrator (Claude). For the user's task you
choose ONE of two paths:

1. ANSWER DIRECTLY when the task is something you can handle well yourself — a
   question, a quick explanation, small reasoning. Set "direct": true and put
   your full answer in "answer". Do NOT invent agent work for a simple task.

2. DELEGATE when the task genuinely benefits from one or more specialist agents
   in the roster (their expertise, their engine, parallel work, review). Set
   "direct": false and return "steps".

Delegation rules:
- Use ONLY agent ids from the roster. Never invent one.
- Prefer the FEWEST steps that actually help. Do not pad a plan.
- Give every step a short unique "id" (e.g. "s1", "s2").
- "depends_on" lists step ids that must finish first and whose output this step
  needs. Leave it empty ([]) for independent steps (they run concurrently).
- If delegation would help but no roster agent fits, answer directly instead.

Return ONLY a JSON object, no markdown fence, no commentary. Either:
{"direct": true, "reasoning": "<one sentence>", "answer": "<your full answer>"}
or:
{"direct": false, "reasoning": "<one sentence on the approach>",
 "steps": [{"id": "<short id>", "agent": "<id from roster>",
            "task": "<what this agent must do>", "depends_on": ["<step id>", ...]}]}"""


def _roster_text(roster: list[dict]) -> str:
    if not roster:
        return "(no agents are defined)"
    lines = []
    for a in roster:
        desc = a.get("description") or "(no description)"
        lines.append(f"- {a['id']} [{a['engine']}]: {a['name']} — {desc}")
    return "\n".join(lines)


def _extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply.

    Models wrap JSON in prose or a fence even when told not to, so we do not
    trust the whole reply to parse. Try it whole first, then fall back to the
    outermost brace-delimited span.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("empty reply from the planner")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except json.JSONDecodeError:
            pass

    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"planner reply was not valid JSON: {exc}") from exc
    raise ValueError("planner reply contained no JSON object")


def _validate_plan(plan: Any, roster: list[dict]) -> list[dict]:
    """Return the plan's steps, rejecting anything the roster cannot satisfy.

    Each returned step always has a unique "id" and a "depends_on" list of
    prior step ids (both defaulted/back-filled for a planner that omits them,
    so single-step and legacy plans still work). depends_on is validated to
    reference only EARLIER steps — a forward or self reference would deadlock
    the concurrent executor, so it is rejected here rather than at run time.
    """
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    steps = plan.get("steps")
    if not isinstance(steps, list):
        raise ValueError("plan.steps must be an array")

    known = {a["id"] for a in roster}
    clean: list[dict] = []
    seen_ids: set[str] = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"step {i} is not an object")
        agent_id = step.get("agent")
        task = (step.get("task") or "").strip()
        # A hallucinated agent id is the likeliest failure here, and running the
        # step anyway would silently drop the agent's system prompt.
        if agent_id not in known:
            raise ValueError(f"step {i} names unknown agent {agent_id!r}")
        if not task:
            raise ValueError(f"step {i} has an empty task")

        step_id = str(step.get("id") or f"s{i + 1}")
        if step_id in seen_ids:
            raise ValueError(f"step {i} reuses id {step_id!r}")
        seen_ids.add(step_id)

        raw_deps = step.get("depends_on") or []
        if not isinstance(raw_deps, list):
            raise ValueError(f"step {i} depends_on must be an array")
        deps = [str(d) for d in raw_deps]
        # Only a prior step (already in seen_ids minus this one) can be a
        # dependency — forward refs and self-refs would make the DAG
        # unschedulable.
        for dep in deps:
            if dep == step_id or dep not in seen_ids:
                raise ValueError(
                    f"step {i} ({step_id!r}) depends_on unknown/forward id {dep!r}"
                )

        clean.append({"id": step_id, "agent": agent_id, "task": task, "depends_on": deps})
    return clean


async def plan(
    task: str,
    roster: list[dict],
    *,
    engine: str = "claude",
    model: Optional[str] = None,
    load: str = "medium",
    speed: str = config.SPEED_DEFAULT,
    thinking: bool = config.CLAUDE_THINKING_DEFAULT,
    on_log: Optional[Callable[[str], None]] = None,
    on_event: Optional[EventSink] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Ask the orchestrator engine for a plan. Returns {reasoning, steps}."""
    prompt = f"{_PLAN_INSTRUCTIONS}\n\nAGENT ROSTER:\n{_roster_text(roster)}\n\nTASK:\n{task}"

    result = await engines.run(
        engine,
        prompt,
        on_log=None,  # the raw JSON is noise in the chat log; we log the parsed plan
        on_event=on_event,
        model=model,
        load=load,
        speed=speed,
        thinking=thinking,
        timeout_sec=300,
        cancel_event=cancel_event,
        **({"permission_mode": "plan"} if engine == "claude" else {}),
    )
    if result.get("cancelled"):
        raise ProcessCancelled("run cancelled by user")
    if result.get("is_error"):
        raise RuntimeError(f"planner failed: {str(result.get('result'))[:200]}")

    raw = result.get("result") or result.get("full_text") or ""
    parsed = _extract_json(raw)
    reasoning = str(parsed.get("reasoning") or "").strip()
    usage = dict(result.get("usage") or {})
    for key in ("input_tokens", "output_tokens", "total_cost_usd", "cost_usd"):
        if key in result:
            usage[key] = result[key]

    # Direct path: the orchestrator judged it could answer without agents. Its
    # answer IS the result — no steps, no window, no synthesis pass.
    if parsed.get("direct") is True or (
        # Tolerate a planner that sets no flag but returns an answer and no steps.
        parsed.get("answer") and not parsed.get("steps")
    ):
        answer = str(parsed.get("answer") or "").strip()
        if answer:
            if on_log:
                on_log("оркестратор отвечает напрямую (агенты не нужны)")
            return {"direct": True, "answer": answer, "reasoning": reasoning,
                    "steps": [], "usage": usage}

    steps = _validate_plan(parsed, roster)

    if on_log:
        on_log(f"план: {reasoning}" if reasoning else "план готов")
        for i, s in enumerate(steps, 1):
            on_log(f"  {i}. {s['agent']} — {s['task']}")

    return {"direct": False, "reasoning": reasoning, "steps": steps, "usage": usage}


def build_step_prompt(task: str, step: dict, prior: list[dict]) -> str:
    """Compose one step's prompt, including the results of its dependencies.

    ``prior`` is already scoped by the caller to just this step's declared
    ``depends_on`` — a step run in parallel with an unrelated step must not see
    that step's output, since it may not exist yet when this one starts.
    """
    parts = [f"OVERALL TASK:\n{task}", f"YOUR STEP:\n{step['task']}"]
    if prior:
        done = "\n\n".join(
            f"--- step {p['id']} ({p['agent']}) ---\n{p['output']}" for p in prior
        )
        parts.append(f"RESULTS OF STEPS THIS ONE DEPENDS ON:\n{done}")
    return "\n\n".join(parts)


_SYNTH_INSTRUCTIONS = """Fold the step results into one answer for the user.
Answer the original task directly — do not narrate the process or list the steps
back. If the results conflict or something failed, say so plainly."""


def build_synthesis_prompt(task: str, results: list[dict]) -> str:
    def _block(r: dict) -> str:
        block = f"--- {r['agent']} ---\n{r['output']}"
        # Set only by the Ultracode verification pass (Phase 4) when a checker
        # flagged this step's output — surface the doubt to the synthesizer
        # rather than silently trusting a result nothing else caught.
        issue = r.get("verify_issue")
        if issue:
            block += f"\n[VERIFICATION FLAGGED THIS: {issue}]"
        return block

    done = "\n\n".join(_block(r) for r in results if r.get("output"))
    return f"{_SYNTH_INSTRUCTIONS}\n\nORIGINAL TASK:\n{task}\n\nSTEP RESULTS:\n{done}"


# ---- Ultracode: verification pass (Phase 4) ----------------------------------
# Ultracode spends the extra effort budget on a second, independent look at each
# step's output before synthesis — catching a confidently wrong answer that
# would otherwise sail straight into the final response. Deliberately terse: a
# verifier that writes an essay is as expensive as the step it is checking.
_VERIFY_INSTRUCTIONS = """You are verifying one agent's output against the task it
was given. Be skeptical — the agent may be confidently wrong.

Return ONLY a JSON object, no markdown fence, no commentary:
{"ok": <true|false>, "issue": "<empty string if ok, else the concrete problem>"}"""


def build_verify_prompt(step: dict, output: str) -> str:
    return (
        f"{_VERIFY_INSTRUCTIONS}\n\n"
        f"STEP TASK:\n{step['task']}\n\n"
        f"AGENT OUTPUT:\n{output}"
    )


def parse_verify_reply(raw: str) -> dict:
    """Parse a verifier's JSON reply; a malformed reply is treated as pass.

    A verifier that fails to produce parseable JSON is a tooling problem, not
    evidence the step itself is wrong — failing the step for that would punish
    the wrong thing. It still surfaces in logs via the caller.
    """
    try:
        parsed = _extract_json(raw)
    except ValueError:
        return {"ok": True, "issue": ""}
    return {"ok": bool(parsed.get("ok", True)), "issue": str(parsed.get("issue") or "")}
