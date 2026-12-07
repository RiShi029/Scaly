from app.decision_engine import rule_based_decision
from app.models import Action, ContainerStats


def _stats(**overrides) -> ContainerStats:
    defaults = dict(
        container_id="abc123",
        container_name="target-app-1",
        status="running",
        cpu_percent=10.0,
        memory_percent=10.0,
        memory_used_bytes=100,
        memory_limit_bytes=1000,
        timestamp=0.0,
    )
    defaults.update(overrides)
    return ContainerStats(**defaults)


def test_scale_up_on_high_cpu():
    decision = rule_based_decision(_stats(cpu_percent=85.0))
    assert decision.action == Action.SCALE_UP


def test_scale_up_on_high_memory():
    decision = rule_based_decision(_stats(memory_percent=90.0))
    assert decision.action == Action.SCALE_UP


def test_scale_down_on_low_utilisation():
    decision = rule_based_decision(_stats(cpu_percent=5.0, memory_percent=10.0))
    assert decision.action == Action.SCALE_DOWN


def test_restart_on_dead_container():
    decision = rule_based_decision(_stats(status="exited"))
    assert decision.action == Action.RESTART


def test_none_when_healthy():
    decision = rule_based_decision(_stats(cpu_percent=40.0, memory_percent=50.0))
    assert decision.action == Action.NONE
