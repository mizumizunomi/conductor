"""Transparent agent outcome metrics for future adaptive routing.

These scorecards describe observed runs; they do not alter the orchestrator's
choices. Human verdicts need enough samples before they can become a safe input
to routing or prompt improvement.
"""
from __future__ import annotations

from . import agents, history


def _run_attributions(run: dict) -> dict[str, bool]:
    params = run.get("params") or {}
    direct_agent = params.get("agent")
    if direct_agent:
        return {str(direct_agent): run.get("status") == "done"}

    attributed: dict[str, list[bool]] = {}
    for step in (run.get("result") or {}).get("steps") or []:
        agent_id = step.get("agent")
        if not agent_id:
            continue
        attributed.setdefault(str(agent_id), []).append(not bool(step.get("is_error")))
    return {agent_id: all(outcomes) for agent_id, outcomes in attributed.items()}


def agent_scorecards(limit: int = 5_000) -> list[dict]:
    roster = agents.list_agents()
    cards = {
        agent["id"]: {
            "agent_id": agent["id"],
            "name": agent.get("name") or agent["id"],
            "engine": agent.get("engine") or "unknown",
            "runs": 0,
            "successful_runs": 0,
            "failed_runs": 0,
            "evaluated_runs": 0,
            "useful_runs": 0,
            "needs_work_runs": 0,
            "total_duration_sec": 0.0,
            "input_tokens": 0,
            "output_tokens": 0,
            "knowledge": {"pending": 0, "accepted": 0, "rejected": 0, "invalidated": 0},
        }
        for agent in roster
    }
    feedback = {
        row["run_id"]: row for row in history.list_run_evaluations(limit=limit)
    }

    for run in history.query_jobs(limit=limit):
        for agent_id, succeeded in _run_attributions(run).items():
            card = cards.get(agent_id)
            if card is None:
                continue
            card["runs"] += 1
            card["successful_runs" if succeeded else "failed_runs"] += 1
            if run.get("started_at") and run.get("finished_at"):
                card["total_duration_sec"] += max(
                    0.0, float(run["finished_at"]) - float(run["started_at"])
                )
            counts = run.get("counts") or {}
            for key in ("input_tokens", "output_tokens"):
                value = counts.get(key)
                if isinstance(value, (int, float)):
                    card[key] += int(value)
            verdict = feedback.get(str(run["id"]), {}).get("verdict")
            if verdict in {"useful", "needs_work"}:
                card["evaluated_runs"] += 1
                card[f"{verdict}_runs"] += 1

    for status in ("pending", "accepted", "rejected", "invalidated"):
        for candidate in history.list_knowledge_candidates(status=status, limit=limit):
            card = cards.get(candidate["agent_id"])
            if card:
                card["knowledge"][status] += 1

    result = []
    for card in cards.values():
        runs = card["runs"]
        evaluated = card["evaluated_runs"]
        card["operational_success_rate"] = (
            round(card["successful_runs"] / runs, 3) if runs else None
        )
        card["human_useful_rate"] = (
            round(card["useful_runs"] / evaluated, 3) if evaluated else None
        )
        card["avg_duration_sec"] = (
            round(card.pop("total_duration_sec") / runs, 2) if runs else None
        )
        card["routing_ready"] = evaluated >= 5
        result.append(card)
    return sorted(result, key=lambda card: (-card["runs"], card["name"].lower()))
