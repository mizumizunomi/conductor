"""Reviewable learning proposals derived from successful agent runs.

Conductor never writes generated observations straight into an agent prompt.
This module creates bounded, evidence-linked candidates; a human accepts or
rejects each candidate before accepted text reaches the existing memory layer.
"""
from __future__ import annotations

import re
from typing import Any

from . import agents, history, memory

_SENSITIVE = re.compile(
    r"(?i)(password|passwd|secret|api[_ -]?key|access[_ -]?token|private[_ -]?key)"
)
_SPACE = re.compile(r"\s+")


def _compact(value: Any, limit: int) -> str:
    return _SPACE.sub(" ", str(value or "")).strip()[:limit]


def _changed_files(result: dict, step: dict | None = None) -> list[str]:
    paths = []
    for artifact in [result.get("artifacts"), (step or {}).get("artifacts")]:
        paths.extend((artifact or {}).get("changed_files") or [])
    return sorted({str(path)[:500] for path in paths})[:40]


def _candidate_for_agent(snapshot: dict, agent_id: str, step: dict | None) -> dict | None:
    params = snapshot.get("params") or {}
    result = snapshot.get("result") or {}
    prompt = _compact(params.get("prompt"), 600)
    output = _compact(
        (step or {}).get("output")
        or result.get("full_text")
        or result.get("result"),
        1_200,
    )
    if len(prompt) < 4 or len(output) < 40:
        return None
    if _SENSITIVE.search(prompt) or _SENSITIVE.search(output):
        return None

    files = _changed_files(result, step)
    evidence = [f"run #{snapshot['id']}"]
    if files:
        evidence.append(f"changed files: {', '.join(files)}")
    content = f"Objective: {prompt}\nOutcome: {output}"
    return {
        "run_id": str(snapshot["id"]),
        "agent_id": agent_id,
        "kind": "experience",
        "title": prompt[:100],
        "content": content,
        "evidence": evidence,
        "confidence": 0.72 if files else 0.55,
    }


def capture_from_run(snapshot: dict) -> list[dict]:
    """Create idempotent candidates for agents that completed useful work."""
    if snapshot.get("status") != "done":
        return []
    result = snapshot.get("result") or {}
    definitions = {agent["id"] for agent in agents.list_agents()}
    candidates: list[dict] = []

    direct_agent = (snapshot.get("params") or {}).get("agent")
    if direct_agent in definitions:
        candidate = _candidate_for_agent(snapshot, direct_agent, None)
        if candidate:
            candidates.append(history.create_knowledge_candidate(candidate))

    for step in result.get("steps") or []:
        agent_id = step.get("agent")
        if agent_id not in definitions or step.get("is_error"):
            continue
        candidate = _candidate_for_agent(snapshot, agent_id, step)
        if candidate:
            candidates.append(history.create_knowledge_candidate(candidate))
    return candidates


def accept(candidate_id: int) -> dict:
    candidate = history.get_knowledge_candidate(candidate_id)
    if candidate is None:
        raise ValueError("knowledge candidate not found")
    if candidate["status"] != "pending":
        raise ValueError("knowledge candidate was already reviewed")
    if agents.get_agent(candidate["agent_id"]) is None:
        raise ValueError("candidate agent no longer exists")
    evidence = "; ".join(candidate.get("evidence") or [])
    note = (
        f"[{candidate['kind']} | confidence {candidate['confidence']:.2f}] "
        f"{candidate['title']}\n{candidate['content']}\nEvidence: {evidence}"
    )
    memory.append(candidate["agent_id"], note)
    return history.review_knowledge_candidate(candidate_id, "accepted")


def reject(candidate_id: int) -> dict:
    candidate = history.get_knowledge_candidate(candidate_id)
    if candidate is None:
        raise ValueError("knowledge candidate not found")
    if candidate["status"] != "pending":
        raise ValueError("knowledge candidate was already reviewed")
    return history.review_knowledge_candidate(candidate_id, "rejected")


def record_feedback_transition(run_id: str, verdict: str) -> int:
    """Append a correction/revalidation when reviewed memory is later relabelled.

    Pending proposals are handled transactionally by ``save_run_evaluation``.
    Accepted memory is append-only, so it cannot be silently deleted; an
    explicit corrective note preserves the audit trail and changes the prompt's
    latest instruction instead.
    """
    if verdict not in {"useful", "needs_work"}:
        raise ValueError("invalid run verdict")
    count = 0
    for candidate in history.knowledge_candidates_for_run(run_id):
        if candidate.get("status") != "accepted":
            continue
        if verdict == "needs_work":
            message = (
                f"[correction | human review | run #{run_id}] Do not generalize the previously "
                "accepted experience from this run. The outcome was later marked Needs work."
            )
        else:
            message = (
                f"[revalidation | human review | run #{run_id}] The outcome was updated to Useful; "
                "this supersedes an earlier negative correction for the same run."
            )
        memory.append(candidate["agent_id"], message)
        count += 1
    return count
