import asyncio
import json
import sqlite3
import sys
import threading

import pytest

from app import agents, claude_runner, codex_runner, config, engines, evaluation, history, jobs, knowledge, main, memory, orchestrator, procio


@pytest.fixture(autouse=True)
def clean_runtime():
    if config.HISTORY_DB.exists():
        config.HISTORY_DB.unlink()
    history.init_db()
    jobs.JOBS.clear()
    jobs.init_id_counter()
    yield
    jobs.JOBS.clear()


def _insert_run(
    run_id="1", *, conversation_id=None, prompt="hello", reply="world", status="done"
):
    now = 1000.0 + int(run_id)
    conn = sqlite3.connect(config.HISTORY_DB)
    try:
        conn.execute(
            "INSERT INTO jobs "
            "(id,type,params,status,logs,steps,counts,result,error,created_at,started_at,finished_at,conversation_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                "chat",
                json.dumps({"prompt": prompt, "conversation_id": conversation_id}),
                status,
                "[]",
                "[]",
                "{}",
                json.dumps({"result": reply, "full_text": reply}),
                None,
                now,
                now,
                now + 1,
                conversation_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_legacy_runs_become_visible_conversation():
    _insert_run()
    assert history.import_legacy_runs() == 1
    conversations = history.list_conversations()
    assert conversations[0]["id"] == "legacy-import"
    assert conversations[0]["runs"] == 1
    assert history.conversation_runs("legacy-import")[0]["params"]["prompt"] == "hello"


def test_thread_context_contains_prior_exchange():
    history.create_conversation("thread", "Thread", 1000.0)
    _insert_run(conversation_id="thread", prompt="remember 4242", reply="remembered")
    context = jobs._thread_context("thread", "999")
    assert "remember 4242" in context
    assert "remembered" in context


def test_conversation_archive_restore_and_pin():
    history.create_conversation("first", "First", 1000.0)
    history.create_conversation("second", "Second", 2000.0)
    assert history.pin_conversation("first", True) is True
    active = history.list_conversations()
    assert [item["id"] for item in active] == ["first", "second"]
    assert active[0]["pinned"] is True

    assert history.archive_conversation("first") is True
    assert [item["id"] for item in history.list_conversations()] == ["second"]
    archived = history.list_conversations(archived=True)
    assert archived[0]["id"] == "first"
    assert archived[0]["pinned"] is False

    assert history.restore_conversation("first") is True
    assert {item["id"] for item in history.list_conversations()} == {"first", "second"}


def test_run_sandbox_can_only_reduce_agent_capability():
    assert config.restrict_sandbox("workspace-write", None) == "read-only"
    assert config.restrict_sandbox("workspace-write", "read-only") == "read-only"
    assert config.restrict_sandbox("workspace-write", "workspace-write") == "workspace-write"
    assert config.restrict_sandbox("read-only", "workspace-write") == "read-only"


def test_job_aggregates_usage_across_model_calls():
    job = jobs.Job("chat", {})
    job.add_usage({"usage": {"input_tokens": 10, "output_tokens": 2}}, "codex")
    job.add_usage({"input_tokens": 3, "output_tokens": 4, "total_cost_usd": 0.25}, "claude")
    assert job.counts["input_tokens"] == 13
    assert job.counts["output_tokens"] == 6
    assert job.counts["total_cost_usd"] == 0.25
    assert job.counts["model_calls"] == 2
    assert job.counts["codex_calls"] == 1
    assert job.counts["claude_calls"] == 1


def test_normalized_activity_is_persisted_with_run():
    job = jobs.Job("chat", {})
    job.persist()
    job.add_activity(
        {
            "kind": "command",
            "title": "npm test",
            "detail": "12 passed",
            "engine": "codex",
            "agent": "executor",
        }
    )
    saved = history.get_job(job.id)
    assert saved["activity"][0]["kind"] == "command"
    assert saved["activity"][0]["title"] == "npm test"
    assert saved["activity"][0]["engine"] == "codex"
    assert saved["activity"][0]["schema"] == "conductor.activity.v1"
    assert saved["activity"][0]["id"] == f"{job.id}:1"


def test_validated_plan_is_exposed_and_persisted():
    job = jobs.Job("orchestrate", {})
    job.set_plan(
        {
            "direct": False,
            "reasoning": "Delegate implementation after analysis.",
            "steps": [
                {
                    "id": "build",
                    "agent": "code-executor",
                    "task": "Implement the change",
                    "depends_on": ["audit"],
                }
            ],
            "provider_private_field": "not exposed",
        }
    )
    saved = history.get_job(job.id)
    assert saved["plan"]["steps"][0]["agent"] == "code-executor"
    assert saved["plan"]["steps"][0]["depends_on"] == ["audit"]
    assert "provider_private_field" not in saved["plan"]


def test_run_pause_is_cooperative_and_resumable():
    async def scenario():
        job = jobs.Job("orchestrate", {})
        job.status = "running"
        assert job.pause() is True
        waiter = asyncio.create_task(job.checkpoint("between steps"))
        await asyncio.sleep(0.12)
        assert job.status == "paused"
        assert job.resume() is True
        await waiter
        assert job.status == "running"
        assert [event["title"] for event in job.activity] == [
            "Pause requested", "Run paused", "Run resumed"
        ]

    asyncio.run(scenario())


def test_terminal_run_can_be_retried_with_provenance():
    source = jobs.Job("chat", {"prompt": "fix it", "conversation_id": "thread"})
    source.status = "error"
    source.error = "failed"
    clone = jobs.retry_run(source.to_dict())
    assert clone.id != source.id
    assert clone.status == "queued"
    assert clone.params["retry_of"] == source.id
    assert clone.params["prompt"] == "fix it"
    assert clone.activity[0]["meta"]["retry_of"] == source.id


def test_successful_agent_run_creates_one_reviewable_learning(monkeypatch):
    monkeypatch.setattr(agents, "list_agents", lambda: [{"id": "executor"}])
    snapshot = {
        "id": "77",
        "status": "done",
        "params": {"agent": "executor", "prompt": "Implement stable retry handling"},
        "result": {
            "full_text": "Added bounded retry handling and verified the behavior with focused tests.",
            "artifacts": {"changed_files": ["app/retry.py", "tests/test_retry.py"]},
        },
    }
    first = knowledge.capture_from_run(snapshot)
    second = knowledge.capture_from_run(snapshot)
    pending = history.list_knowledge_candidates()
    assert len(first) == 1
    assert len(second) == 1
    assert len(pending) == 1
    assert pending[0]["agent_id"] == "executor"
    assert pending[0]["evidence"][0] == "run #77"
    assert pending[0]["confidence"] == 0.72


def test_accepted_learning_reaches_agent_memory_only_after_review(monkeypatch):
    candidate = history.create_knowledge_candidate(
        {
            "run_id": "88",
            "agent_id": "executor",
            "kind": "experience",
            "title": "Verified implementation",
            "content": "Objective: ship it\nOutcome: tests passed",
            "evidence": ["run #88"],
            "confidence": 0.72,
        }
    )
    written = {}
    monkeypatch.setattr(agents, "get_agent", lambda agent_id: {"id": agent_id})
    monkeypatch.setattr(memory, "append", lambda agent_id, note: written.update(agent=agent_id, note=note))
    reviewed = knowledge.accept(candidate["id"])
    assert reviewed["status"] == "accepted"
    assert written["agent"] == "executor"
    assert "run #88" in written["note"]


def test_sensitive_run_is_not_proposed_as_agent_memory(monkeypatch):
    monkeypatch.setattr(agents, "list_agents", lambda: [{"id": "executor"}])
    snapshot = {
        "id": "99",
        "status": "done",
        "params": {"agent": "executor", "prompt": "Store this API key safely"},
        "result": {"full_text": "The secret was configured and the integration now works correctly."},
    }
    assert knowledge.capture_from_run(snapshot) == []
    assert history.list_knowledge_candidates() == []


def test_terminal_run_evaluation_is_durable_and_editable():
    job = jobs.Job("chat", {"agent": "executor", "prompt": "ship it"})
    job.status = "done"
    job.finished_at = job.created_at + 2
    job.persist()
    first = history.save_run_evaluation(job.id, "useful", "worked")
    second = history.save_run_evaluation(job.id, "needs_work", "missing test")
    assert first["created_at"] == second["created_at"]
    assert second["verdict"] == "needs_work"
    assert history.get_run_evaluation(job.id)["note"] == "missing test"


def test_needs_work_feedback_quarantines_pending_learning_and_is_reversible():
    job = jobs.Job("chat", {"agent": "executor", "prompt": "ship it"})
    job.status = "done"
    job.persist()
    candidate = history.create_knowledge_candidate(
        {
            "run_id": job.id,
            "agent_id": "executor",
            "kind": "experience",
            "title": "Ship it",
            "content": "Objective: ship it\nOutcome: completed with a regression",
            "evidence": [f"run #{job.id}"],
            "confidence": 0.72,
        }
    )

    history.save_run_evaluation(job.id, "needs_work", "regression found")
    quarantined = history.get_knowledge_candidate(candidate["id"])
    assert quarantined["status"] == "invalidated"
    assert quarantined["human_verdict"] == "needs_work"
    assert quarantined["human_note"] == "regression found"
    assert history.list_knowledge_candidates(status="pending") == []

    history.save_run_evaluation(job.id, "useful", "fixed and rechecked")
    restored = history.get_knowledge_candidate(candidate["id"])
    assert restored["status"] == "pending"
    assert restored["human_verdict"] == "useful"
    assert restored["reviewed_at"] is None


def test_candidate_created_after_negative_review_starts_invalidated():
    job = jobs.Job("chat", {"agent": "executor"})
    job.status = "done"
    job.persist()
    history.save_run_evaluation(job.id, "needs_work", "not reliable")

    candidate = history.create_knowledge_candidate(
        {
            "run_id": job.id,
            "agent_id": "executor",
            "kind": "experience",
            "title": "Late candidate",
            "content": "Objective: test\nOutcome: output",
            "evidence": [f"run #{job.id}"],
            "confidence": 0.55,
        }
    )
    assert candidate["status"] == "invalidated"
    assert candidate["human_verdict"] == "needs_work"


def test_accepted_learning_gets_append_only_human_correction(monkeypatch):
    candidate = history.create_knowledge_candidate(
        {
            "run_id": "108",
            "agent_id": "executor",
            "kind": "experience",
            "title": "Previously accepted",
            "content": "Objective: test\nOutcome: looked correct",
            "evidence": ["run #108"],
            "confidence": 0.72,
        }
    )
    history.review_knowledge_candidate(candidate["id"], "accepted")
    notes = []
    monkeypatch.setattr(memory, "append", lambda agent_id, note: notes.append((agent_id, note)))

    assert knowledge.record_feedback_transition("108", "needs_work") == 1
    assert notes[0][0] == "executor"
    assert "Do not generalize" in notes[0][1]
    assert "run #108" in notes[0][1]


def test_active_run_cannot_be_evaluated():
    job = jobs.Job("chat", {"agent": "executor"})
    job.status = "running"
    job.persist()
    with pytest.raises(ValueError, match="active run"):
        history.save_run_evaluation(job.id, "useful")


def test_agent_scorecard_separates_completion_from_human_quality(monkeypatch):
    monkeypatch.setattr(
        agents,
        "list_agents",
        lambda: [{"id": "executor", "name": "Executor", "engine": "codex"}],
    )
    useful = jobs.Job("chat", {"agent": "executor"})
    useful.status = "done"
    useful.started_at = 10
    useful.finished_at = 14
    useful.counts = {"input_tokens": 8, "output_tokens": 3}
    useful.persist()
    history.save_run_evaluation(useful.id, "useful")

    unhelpful = jobs.Job("chat", {"agent": "executor"})
    unhelpful.status = "done"
    unhelpful.started_at = 20
    unhelpful.finished_at = 22
    unhelpful.persist()
    history.save_run_evaluation(unhelpful.id, "needs_work")

    card = evaluation.agent_scorecards()[0]
    assert card["runs"] == 2
    assert card["operational_success_rate"] == 1.0
    assert card["human_useful_rate"] == 0.5
    assert card["avg_duration_sec"] == 3.0
    assert card["routing_ready"] is False


def test_claude_events_normalize_messages_and_tool_calls():
    activity = []
    text = []
    claude_runner._handle_event(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "Inspecting the project"},
                    {"type": "tool_use", "id": "tool-1", "name": "Read", "input": {"file_path": "app.py"}},
                ]
            },
        },
        text,
        None,
        activity.append,
    )
    assert text == ["Inspecting the project"]
    assert [event["kind"] for event in activity] == ["message", "tool"]
    assert activity[1]["title"] == "Read"
    assert "app.py" in activity[1]["detail"]


def test_codex_events_normalize_command_and_file_changes():
    command = codex_runner._activity_from_event(
        {
            "type": "item.completed",
            "item": {
                "id": "1",
                "type": "command_execution",
                "command": "npm test",
                "aggregated_output": "3 passed",
                "exit_code": 0,
            },
        }
    )[0]
    files = codex_runner._activity_from_event(
        {
            "type": "item.completed",
            "item": {"id": "2", "type": "file_change", "changes": [{"path": "src/App.jsx"}]},
        }
    )[0]
    assert command["kind"] == "command"
    assert command["title"] == "npm test"
    assert command["meta"]["exit_code"] == 0
    assert files["kind"] == "file"
    assert "src/App.jsx" in files["detail"]


def test_engine_dispatch_preserves_structured_event_sink(monkeypatch):
    events = []

    async def fake_codex(prompt, **kwargs):
        kwargs["on_event"]({"kind": "command", "title": "git status", "detail": "clean"})
        return {"result": "ok", "full_text": "ok", "usage": {}, "is_error": False}

    monkeypatch.setattr(codex_runner, "run_codex", fake_codex)
    result = asyncio.run(engines.run("codex", "inspect", on_event=events.append))
    assert result["result"] == "ok"
    assert events == [{"kind": "command", "title": "git status", "detail": "clean"}]


def test_artifact_delta_reports_only_files_changed_during_run():
    before = {"root": "repo", "files": {"already.txt": "old", "same.txt": "same"}}
    after = {
        "root": "repo",
        "files": {"already.txt": "new", "same.txt": "same", "created.txt": "hash"},
    }
    assert jobs._git_artifact_delta(before, after) == {
        "workspace": "repo",
        "changed_files": ["already.txt", "created.txt"],
    }


def test_auto_orchestrator_receives_thread_context_and_records_planner_usage(monkeypatch):
    history.create_conversation("thread", "Thread", 1000.0)
    _insert_run(conversation_id="thread", prompt="my code is 4242", reply="noted")
    captured = {}

    async def fake_plan(task, roster, **kwargs):
        captured["task"] = task
        return {
            "direct": True,
            "answer": "4242",
            "reasoning": "context",
            "steps": [],
            "usage": {"input_tokens": 7, "output_tokens": 1},
        }

    monkeypatch.setattr(orchestrator, "plan", fake_plan)
    monkeypatch.setattr(agents, "list_agents", lambda: [])
    jobs.init_id_counter()
    job = jobs.Job(
        "orchestrate",
        {"prompt": "what is my code?", "conversation_id": "thread", "engine": "claude"},
    )
    result = asyncio.run(jobs._run_orchestrate(job))
    assert "my code is 4242" in captured["task"]
    assert result["result"] == "4242"
    assert job.counts["input_tokens"] == 7
    assert job.counts["model_calls"] == 1


def test_queued_run_can_be_cancelled():
    job = jobs.Job("chat", {})
    jobs.JOBS[job.id] = job
    assert jobs.cancel_run(job.id) is True
    assert job.status == "cancelled"
    assert job.cancel_event.is_set()
    assert jobs.cancel_run(job.id) is False


def test_process_cancellation_kills_child(tmp_path):
    event = threading.Event()
    timer = threading.Timer(0.2, event.set)
    timer.start()
    try:
        with pytest.raises(procio.ProcessCancelled):
            procio.popen_stream(
                [sys.executable, "-c", "import time; time.sleep(20)"],
                str(tmp_path),
                None,
                30,
                cancel_event=event,
            )
    finally:
        timer.cancel()


def test_claude_agent_tool_policy_reaches_cli(monkeypatch):
    captured = {}

    def fake_popen(args, *rest):
        captured["args"] = args
        line_handler = rest[1]
        line_handler(json.dumps({"type": "result", "result": "ok", "is_error": False}))
        return 0, []

    monkeypatch.setattr(claude_runner, "popen_stream", fake_popen)
    result = asyncio.run(
        claude_runner.run_claude(
            "test",
            permission_mode="plan",
            allowed_tools=["Read", "Grep"],
            disallowed_tools=["Write", "Edit", "Bash"],
        )
    )
    assert result["result"] == "ok"
    args = captured["args"]
    assert args[args.index("--permission-mode") + 1] == "plan"
    assert args[args.index("--allowedTools") + 1] == "Read Grep"
    assert args[args.index("--disallowedTools") + 1] == "Write Edit Bash"


def test_engine_specific_effort_profiles_do_not_cross_provider_boundary():
    assert config.effort_levels("claude") == [
        "low", "medium", "high", "extra_high", "max", "ultracode"
    ]
    assert config.effort_levels("codex") == [
        "low", "medium", "high", "xhigh", "ultra"
    ]
    assert engines.resolve_load("claude", "extra_high") == "max"
    assert engines.resolve_load("codex", "ultra") == "ultra"
    assert config.bridge_effort("claude", "codex", "ultracode") == "ultra"
    assert config.bridge_effort("codex", "claude", "xhigh") == "extra_high"
    with pytest.raises(ValueError, match="unknown codex effort"):
        engines.resolve_load("codex", "ultracode")
    with pytest.raises(ValueError, match="unknown claude effort"):
        engines.resolve_load("claude", "ultra")


def test_capabilities_publish_effort_and_runtime_mode_per_engine():
    caps = main.capabilities()
    assert caps["effort_profiles"]["claude"]["levels"][-1] == "ultracode"
    assert caps["effort_profiles"]["codex"]["levels"][-1] == "ultra"
    assert caps["engine_modes"] == {
        "claude": {"control": "thinking", "default": True},
        "codex": {"control": "fast", "default": False},
    }


@pytest.mark.parametrize("thinking,disabled", [(True, "0"), (False, "1")])
def test_claude_thinking_is_a_real_per_run_cli_control(monkeypatch, thinking, disabled):
    captured = {}

    def fake_popen(args, *rest):
        captured["args"] = args
        captured["env"] = rest[6]
        with open(args[args.index("--settings") + 1], encoding="utf-8") as settings_file:
            captured["settings"] = json.load(settings_file)
        rest[1](json.dumps({"type": "result", "result": "ok", "is_error": False}))
        return 0, []

    monkeypatch.setattr(claude_runner, "popen_stream", fake_popen)
    result = asyncio.run(
        claude_runner.run_claude("test", effort="max", thinking=thinking)
    )
    args = captured["args"]
    assert captured["settings"]["alwaysThinkingEnabled"] is thinking
    assert captured["env"]["CLAUDE_CODE_DISABLE_THINKING"] == disabled
    assert result["thinking"] is thinking
    assert result["native_effort"] == "max"


def test_codex_ultra_and_fast_reach_native_config(monkeypatch):
    captured = {}

    def fake_popen(args, *rest):
        captured["args"] = args
        rest[1](json.dumps({
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "ok"},
        }))
        rest[1](json.dumps({"type": "turn.completed", "usage": {"output_tokens": 1}}))
        return 0, []

    monkeypatch.setattr(codex_runner, "popen_stream", fake_popen)
    result = asyncio.run(
        codex_runner.run_codex("test", effort="ultra", service_tier="fast")
    )
    assert "model_reasoning_effort=ultra" in captured["args"]
    assert "service_tier=fast" in captured["args"]
    assert result["native_effort"] == "ultra"
    assert result["service_tier"] == "fast"


def test_claude_max_adds_deep_turn_guidance_without_changing_extra_high(monkeypatch):
    captured = []

    async def fake_claude(prompt, **kwargs):
        captured.append((prompt, kwargs))
        return {"result": "ok", "full_text": "ok", "is_error": False}

    monkeypatch.setattr(claude_runner, "run_claude", fake_claude)
    asyncio.run(engines._run_once("claude", "task", load="extra_high"))
    asyncio.run(engines._run_once("claude", "task", load="max", thinking=False))
    assert captured[0][0] == "task"
    assert captured[0][1]["effort"] == "max"
    assert captured[1][0].startswith("ultrathink\n\n")
    assert captured[1][1]["thinking"] is False
