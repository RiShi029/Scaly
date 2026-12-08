import uuid

import pytest

from app import memory_service
from app.config import settings
from app.evaluation_service import EVAL_STATS, _label, label_pending_decisions, shadow_compare
from app.models import Action, ContainerStats, ScalingDecision, Severity


def _stats(container: str, cpu: float = 50.0, mem: float = 30.0, timestamp: float = 1_000_000.0) -> ContainerStats:
    return ContainerStats(
        container_id="abc",
        container_name=container,
        status="running",
        cpu_percent=cpu,
        memory_percent=mem,
        memory_used_bytes=100,
        memory_limit_bytes=1000,
        timestamp=timestamp,
    )


def _ai_decision(action=Action.SCALE_UP) -> ScalingDecision:
    return ScalingDecision(
        action=action,
        reason="because reasons",
        severity=Severity.HIGH,
        summary="summary",
        fix_plan=["step"],
        source="AI",
    )


@pytest.fixture(autouse=True)
def _reset_eval_stats():
    EVAL_STATS.__init__()
    yield


@pytest.fixture
def container_name():
    name = f"test-container-{uuid.uuid4().hex[:8]}"
    yield name
    rows = memory_service._decisions.get(where={"container": name})
    if rows["ids"]:
        memory_service._decisions.delete(ids=rows["ids"])


def test_label_backfired_above_threshold():
    assert _label(cpu_percent=90.0, memory_percent=30.0) == "BACKFIRED"
    assert _label(cpu_percent=20.0, memory_percent=95.0) == "BACKFIRED"


def test_label_success_below_low_threshold():
    assert _label(cpu_percent=10.0, memory_percent=10.0) == "SUCCESS"


def test_label_neutral_in_between():
    assert _label(cpu_percent=50.0, memory_percent=50.0) == "NEUTRAL"


def test_shadow_compare_records_agreement():
    # CPU at 90% -> rule engine would also say SCALE_UP
    stats = _stats("target-app-1", cpu=90.0)
    shadow_compare(stats, _ai_decision(Action.SCALE_UP))
    assert EVAL_STATS.ai_decisions == 1
    assert EVAL_STATS.agreements == 1
    assert EVAL_STATS.agreement_rate == 1.0
    assert EVAL_STATS.disagreements == []


def test_shadow_compare_records_disagreement():
    # CPU at 90% -> rule engine says SCALE_UP, AI says NONE -> disagreement
    stats = _stats("target-app-1", cpu=90.0)
    shadow_compare(stats, _ai_decision(Action.NONE))
    assert EVAL_STATS.ai_decisions == 1
    assert EVAL_STATS.agreements == 0
    assert EVAL_STATS.agreement_rate == 0.0
    assert len(EVAL_STATS.disagreements) == 1
    assert EVAL_STATS.disagreements[0]["rule_action"] == "SCALE_UP"
    assert EVAL_STATS.disagreements[0]["ai_action"] == "NONE"


def test_shadow_compare_no_longer_disagrees_at_min_replicas():
    # CPU/mem low, AI correctly says NONE (can't scale down below the
    # minimum) — before replica_count was threaded through, the rule engine
    # would still say SCALE_DOWN here, counting as a false disagreement
    # even though SCALE_DOWN could never execute at 1 replica.
    stats = _stats("target-app-1", cpu=5.0, mem=10.0)
    shadow_compare(stats, _ai_decision(Action.NONE), replica_count=1)
    assert EVAL_STATS.agreements == 1
    assert EVAL_STATS.disagreements == []


def test_label_pending_decisions_labels_old_enough_decision(container_name, monkeypatch):
    monkeypatch.setattr(settings, "monitor_interval_seconds", 15)
    monkeypatch.setattr(settings, "eval_lookahead_cycles", 2)

    decided_at = _stats(container_name, cpu=90.0, timestamp=1_000_000.0)
    memory_service.save_decision(decided_at, _ai_decision(Action.SCALE_UP))

    # 30s later (2 cycles) and now healthy -> the SCALE_UP worked.
    later = _stats(container_name, cpu=10.0, mem=10.0, timestamp=1_000_030.0)
    label_pending_decisions(container_name, later)

    rows = memory_service._decisions.get(where={"container": container_name})
    assert rows["metadatas"][0]["outcome"] == "SUCCESS"
    assert EVAL_STATS.outcomes["SUCCESS"] == 1


def test_label_pending_decisions_skips_decision_too_recent(container_name, monkeypatch):
    monkeypatch.setattr(settings, "monitor_interval_seconds", 15)
    monkeypatch.setattr(settings, "eval_lookahead_cycles", 2)

    decided_at = _stats(container_name, cpu=90.0, timestamp=1_000_000.0)
    memory_service.save_decision(decided_at, _ai_decision(Action.SCALE_UP))

    # Only 10s later — not due for evaluation yet.
    soon = _stats(container_name, cpu=10.0, mem=10.0, timestamp=1_000_010.0)
    label_pending_decisions(container_name, soon)

    rows = memory_service._decisions.get(where={"container": container_name})
    assert rows["metadatas"][0]["outcome"] == "PENDING"
    assert EVAL_STATS.outcomes["SUCCESS"] == 0
