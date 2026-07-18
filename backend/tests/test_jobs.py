"""Focused coverage for app/jobs.py — the execution center (PLAN.md P2).

app/jobs.py is the largest and highest-risk backend module (job lifecycle,
worker pool, per-workspace writer lock, DAG execution, cancellation) and had
no dedicated test file: everything here was previously exercised only
indirectly through test_core.py. These tests target the specific behaviors
that file does not cover: writer-lock serialization, the worker pool's
concurrency cap, retry's terminal-only guard, truthful-empty-result handling,
cancellation propagation, and DAG dependency/parallelism.
"""
import asyncio

import pytest

from app import agents, config, engines, history, jobs


@pytest.fixture(autouse=True)
def clean_runtime():
    if config.HISTORY_DB.exists():
        config.HISTORY_DB.unlink()
    history.init_db()
    jobs.JOBS.clear()
    jobs.init_id_counter()
    yield
    jobs.JOBS.clear()


def test_workspace_write_guard_serializes_two_writers_on_the_same_cwd():
    """Critical invariant #2 (Code Map): same-workspace writers must serialize."""
    async def scenario():
        order = []
        release_first = asyncio.Event()

        async def writer(label, should_wait):
            async with jobs._workspace_write_guard("C:/shared/workspace", "workspace-write"):
                order.append(f"{label}:enter")
                if should_wait:
                    await release_first.wait()
                order.append(f"{label}:exit")

        first = asyncio.create_task(writer("first", True))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(writer("second", False))
        await asyncio.sleep(0.05)
        # The second writer must not have entered yet — it is blocked behind the lock.
        assert order == ["first:enter"]
        release_first.set()
        await asyncio.gather(first, second)
        assert order == ["first:enter", "first:exit", "second:enter", "second:exit"]

    asyncio.run(scenario())


def test_workspace_write_guard_lets_read_only_work_run_concurrently():
    async def scenario():
        order = []
        both_entered = asyncio.Event()
        entered_count = 0

        async def reader(label):
            nonlocal entered_count
            async with jobs._workspace_write_guard("C:/shared/workspace", "read-only"):
                order.append(f"{label}:enter")
                entered_count += 1
                if entered_count == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), timeout=1)
                order.append(f"{label}:exit")

        await asyncio.wait_for(
            asyncio.gather(reader("a"), reader("b")), timeout=1
        )
        assert order[0] == "a:enter" and order[1] == "b:enter"

    asyncio.run(scenario())


def test_worker_pool_caps_concurrency_and_drains_the_queue():
    """Phase 6: independent jobs run up to MAX_CONCURRENT_JOBS at once, never more."""
    async def scenario():
        active = 0
        seen_max = 0
        lock = asyncio.Lock()
        release = asyncio.Event()

        async def fake_run_job(job):
            nonlocal active, seen_max
            async with lock:
                active += 1
                seen_max = max(seen_max, active)
            await release.wait()
            async with lock:
                active -= 1
            return {"is_error": False, "result": "ok", "full_text": "ok"}

        original_run_job = jobs._run_job
        jobs._run_job = fake_run_job
        submitted = [jobs.enqueue("chat", {"prompt": f"job {i}"}) for i in range(jobs.MAX_CONCURRENT_JOBS + 2)]
        jobs.start_worker()
        try:
            await asyncio.sleep(0.25)
            assert seen_max == jobs.MAX_CONCURRENT_JOBS, (
                f"expected exactly {jobs.MAX_CONCURRENT_JOBS} concurrent jobs, saw {seen_max}"
            )
            release.set()
            await asyncio.sleep(0.25)
            assert all(job.status == "done" for job in submitted)
        finally:
            jobs._run_job = original_run_job
            for task in jobs._worker_tasks:
                task.cancel()
            jobs._worker_tasks.clear()
            while not jobs._queue.empty():
                jobs._queue.get_nowait()
                jobs._queue.task_done()

    asyncio.run(scenario())


def test_retry_run_rejects_a_still_active_source():
    for status in ("queued", "running", "pausing", "paused"):
        source = jobs.Job("chat", {"prompt": "x"})
        source.status = status
        with pytest.raises(ValueError):
            jobs.retry_run(source.to_dict())


def test_empty_successful_result_is_reported_as_an_error(monkeypatch):
    """Invariant #6: a clean exit with no text must not read as a silent success."""
    async def fake_run(engine, prompt, **kwargs):
        return {"is_error": False, "result": "", "full_text": "   "}

    monkeypatch.setattr(engines, "run", fake_run)
    monkeypatch.setattr(agents, "get_agent", lambda agent_id: None)
    job = jobs.Job("chat", {"prompt": "hello", "engine": "claude"})
    result = asyncio.run(jobs._run_chat(job))
    assert result["is_error"] is True
    assert "пустой" in result["result"]
    assert job.status != "done"


def test_run_chat_propagates_cancellation_from_the_engine(monkeypatch):
    async def fake_run(engine, prompt, **kwargs):
        return {"is_error": True, "cancelled": True, "result": "run cancelled by user", "full_text": ""}

    monkeypatch.setattr(engines, "run", fake_run)
    monkeypatch.setattr(agents, "get_agent", lambda agent_id: None)
    job = jobs.Job("chat", {"prompt": "hello", "engine": "claude"})
    with pytest.raises(engines.ProcessCancelled):
        asyncio.run(jobs._run_chat(job))


def test_plan_dag_only_starts_a_step_after_its_dependency_finishes(monkeypatch):
    order = []

    async def fake_run(engine, prompt, **kwargs):
        agent = kwargs.get("model") or "?"
        return {"is_error": False, "result": "ok", "full_text": "ok"}

    async def fake_run_one_step(job, task, step, by_id, p, load, prior, label):
        order.append(f"{step['id']}:start")
        if step["id"] == "audit":
            await asyncio.sleep(0.08)
        order.append(f"{step['id']}:end")
        return {"id": step["id"], "agent": step["agent"], "engine": "claude", "output": "ok", "is_error": False, "metrics": {}}

    monkeypatch.setattr(jobs, "_run_one_step", fake_run_one_step)
    job = jobs.Job("orchestrate", {})
    steps = [
        {"id": "audit", "agent": "analyst", "depends_on": []},
        {"id": "build", "agent": "code-executor", "depends_on": ["audit"]},
    ]
    by_id = {"analyst": {"id": "analyst", "name": "Analyst"}, "code-executor": {"id": "code-executor", "name": "Executor"}}
    asyncio.run(jobs._run_plan_dag(job, "task", steps, by_id, {}, "medium", parallel=False))
    assert order == ["audit:start", "audit:end", "build:start", "build:end"]


def test_plan_dag_runs_independent_steps_concurrently_when_parallel(monkeypatch):
    started = []
    release = asyncio.Event()

    async def fake_run_one_step(job, task, step, by_id, p, load, prior, label):
        started.append(step["id"])
        if len(started) < 2:
            await asyncio.wait_for(release.wait(), timeout=1)
        else:
            release.set()
        return {"id": step["id"], "agent": step["agent"], "engine": "claude", "output": "ok", "is_error": False, "metrics": {}}

    monkeypatch.setattr(jobs, "_run_one_step", fake_run_one_step)
    job = jobs.Job("orchestrate", {})
    steps = [
        {"id": "a", "agent": "analyst", "depends_on": []},
        {"id": "b", "agent": "code-executor", "depends_on": []},
    ]
    by_id = {"analyst": {"id": "analyst", "name": "Analyst"}, "code-executor": {"id": "code-executor", "name": "Executor"}}
    result = asyncio.run(
        asyncio.wait_for(
            jobs._run_plan_dag(job, "task", steps, by_id, {}, "ultracode", parallel=True), timeout=1
        )
    )
    assert set(result.keys()) == {"a", "b"}
    assert set(started) == {"a", "b"}
