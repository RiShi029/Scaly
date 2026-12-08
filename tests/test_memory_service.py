import uuid

import pytest

from app import memory_service
from app.config import settings
from app.models import Action, ContainerStats, ScalingDecision, Severity


def _stats(container: str, cpu: float = 50.0, mem: float = 30.0) -> ContainerStats:
    return ContainerStats(
        container_id="abc",
        container_name=container,
        status="running",
        cpu_percent=cpu,
        memory_percent=mem,
        memory_used_bytes=100,
        memory_limit_bytes=1000,
        timestamp=1_000_000.0,
    )


def _decision(action=Action.SCALE_UP) -> ScalingDecision:
    return ScalingDecision(
        action=action,
        reason="CPU high",
        severity=Severity.HIGH,
        summary="scale up",
        fix_plan=["add a replica"],
        source="RULE",
    )


@pytest.fixture
def container_name():
    """A unique container name per test so tests never see each other's
    data and never collide with real application history in .chroma/.
    """
    name = f"test-container-{uuid.uuid4().hex[:8]}"
    yield name
    for collection in (memory_service._snapshots, memory_service._decisions):
        rows = collection.get(where={"container": name})
        if rows["ids"]:
            collection.delete(ids=rows["ids"])


def test_no_history_returns_none_for_unseen_container(container_name):
    assert memory_service.get_similar_context(_stats(container_name)) is None


def test_saved_snapshot_is_retrievable(container_name):
    memory_service.save_snapshot(_stats(container_name, cpu=85.0))
    context = memory_service.get_similar_context(_stats(container_name, cpu=84.0))
    assert context is not None
    assert "Similar past metric snapshots" in context
    assert container_name in context


def test_saved_decision_is_retrievable(container_name):
    stats = _stats(container_name, cpu=90.0)
    memory_service.save_decision(stats, _decision(Action.SCALE_UP))
    context = memory_service.get_similar_context(stats)
    assert context is not None
    assert "Similar past scaling decisions" in context
    assert "SCALE_UP" in context


def test_context_is_scoped_per_container(container_name):
    other = f"{container_name}-other"
    memory_service.save_snapshot(_stats(other, cpu=85.0))
    try:
        context = memory_service.get_similar_context(_stats(container_name, cpu=85.0))
        assert context is None  # the other container's history must not leak in
    finally:
        rows = memory_service._snapshots.get(where={"container": other})
        memory_service._snapshots.delete(ids=rows["ids"])


def test_retention_prunes_oldest_rows(container_name, monkeypatch):
    monkeypatch.setattr(settings, "memory_retention", 2)
    for i in range(5):
        memory_service.save_snapshot(_stats(container_name, cpu=float(i)))

    rows = memory_service._snapshots.get(where={"container": container_name})
    assert len(rows["ids"]) <= 2


def test_blocked_decision_is_marked_not_executed(container_name):
    stats = _stats(container_name, cpu=10.0, mem=10.0)
    memory_service.save_decision(stats, _decision(Action.SCALE_DOWN), acted=False)

    rows = memory_service._decisions.get(where={"container": container_name})
    assert rows["metadatas"][0]["outcome"] == "NOT_EXECUTED"


def test_executed_decision_stays_pending(container_name):
    stats = _stats(container_name, cpu=90.0)
    memory_service.save_decision(stats, _decision(Action.SCALE_UP), acted=True)

    rows = memory_service._decisions.get(where={"container": container_name})
    assert rows["metadatas"][0]["outcome"] == "PENDING"
