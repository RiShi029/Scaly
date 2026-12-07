"""Orchestrates one monitor → decide → act cycle.

Kept deliberately simple for Phase 1: only the base container's metrics
drive the decision (mirrors the pattern used to avoid a scale-up/down
feedback loop where newly spawned replicas trigger their own scaling).
Phase 2 swaps `rule_based_decision` for an LLM call with this exact
function as the fallback — nothing else changes.
"""

import logging
import time
from dataclasses import dataclass, field

from app.config import settings
from app.decision_engine import rule_based_decision
from app.docker_service import docker_service
from app.models import Action, ContainerStats, ScalingDecision

log = logging.getLogger("scaly.scaler")

MAX_HISTORY = 50


@dataclass
class SchedulerState:
    last_stats: ContainerStats | None = None
    last_decision: ScalingDecision | None = None
    last_action_time: float = 0.0
    history: list[dict] = field(default_factory=list)

    def record(self, stats: ContainerStats, decision: ScalingDecision, acted: bool) -> None:
        self.history.append(
            {
                "timestamp": stats.timestamp,
                "cpu_percent": stats.cpu_percent,
                "memory_percent": stats.memory_percent,
                "decision": decision.model_dump(),
                "acted": acted,
                "replica_count": docker_service.get_current_replica_count(),
            }
        )
        if len(self.history) > MAX_HISTORY:
            self.history.pop(0)


state = SchedulerState()


def monitor_and_scale() -> None:
    containers = docker_service.list_managed_containers()
    if not containers:
        log.warning("No managed containers found — nothing to monitor")
        return

    base = next((c for c in containers if c.name == settings.base_container_name), None)
    if base is None:
        log.warning("Base container '%s' not found", settings.base_container_name)
        return

    stats = docker_service.get_container_stats(base)
    if stats is None:
        return
    state.last_stats = stats

    decision = rule_based_decision(stats)
    state.last_decision = decision

    now = time.time()
    in_cooldown = (now - state.last_action_time) < settings.cooldown_seconds
    acted = False

    if decision.action != Action.NONE and not in_cooldown:
        acted = _execute(decision, base.name)
        if acted:
            state.last_action_time = now
    elif decision.action != Action.NONE and in_cooldown:
        log.debug("Decision %s skipped — cooldown active", decision.action)

    state.record(stats, decision, acted)
    log.info(
        "Decision: action=%s severity=%s source=%s reason=%s",
        decision.action,
        decision.severity,
        decision.source,
        decision.reason,
    )


def _execute(decision: ScalingDecision, base_name: str) -> bool:
    if decision.action == Action.SCALE_UP:
        return docker_service.scale_up() is not None
    if decision.action == Action.SCALE_DOWN:
        return docker_service.scale_down() is not None
    if decision.action == Action.RESTART:
        return docker_service.restart_container(base_name)
    return False
