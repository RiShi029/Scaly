"""Orchestrates one monitor → decide → act cycle.

Only the base container's metrics drive the decision (avoids a
scale-up/down feedback loop where newly spawned replicas trigger their
own scaling). `decision_engine.decide()` tries the Groq LLM first (if
configured) and transparently falls back to the rule engine — this
module doesn't know or care which one actually produced the decision.
"""

import logging
import time
from dataclasses import dataclass, field

from app.config import settings
from app.decision_engine import decide
from app.docker_service import docker_service
from app.evaluation_service import label_pending_decisions
from app.memory_service import save_decision, save_snapshot
from app.models import Action, ContainerStats, ScalingDecision
from app.restart_backoff import restart_backoff_seconds
from app.smoothing import RollingWindow

log = logging.getLogger("scaly.scaler")

MAX_HISTORY = 50


@dataclass
class SchedulerState:
    last_raw_stats: ContainerStats | None = None
    last_stats: ContainerStats | None = None  # smoothed — what the decision actually saw
    last_decision: ScalingDecision | None = None
    last_action_time: float = 0.0  # scale-up/scale-down cooldown only
    restart_count: int = 0  # consecutive restarts since the container last stayed healthy
    last_restart_time: float = 0.0
    history: list[dict] = field(default_factory=list)

    def record(
        self, raw: ContainerStats, smoothed: ContainerStats, decision: ScalingDecision, acted: bool
    ) -> None:
        self.history.append(
            {
                "timestamp": raw.timestamp,
                "raw_cpu_percent": raw.cpu_percent,
                "raw_memory_percent": raw.memory_percent,
                "smoothed_cpu_percent": smoothed.cpu_percent,
                "smoothed_memory_percent": smoothed.memory_percent,
                "decision": decision.model_dump(),
                "acted": acted,
                "replica_count": docker_service.get_current_replica_count(),
            }
        )
        if len(self.history) > MAX_HISTORY:
            self.history.pop(0)


state = SchedulerState()
_cpu_window = RollingWindow(maxlen=settings.smoothing_window)


def monitor_and_scale() -> None:
    removed = docker_service.remove_dead_replicas()
    if removed:
        log.info("Cleaned up %d dead replica(s)", removed)

    base = docker_service.get_base_container()
    if base is None:
        return

    raw_stats = docker_service.get_container_stats(base)
    if raw_stats is None:
        return
    state.last_raw_stats = raw_stats

    now = time.time()
    if (
        state.restart_count > 0
        and raw_stats.status == "running"
        and (now - state.last_restart_time) >= settings.restart_backoff_reset_seconds
    ):
        # Stayed healthy long enough — this isn't a crash loop anymore.
        state.restart_count = 0

    smoothed_stats = _cpu_window.add(raw_stats)
    state.last_stats = smoothed_stats

    decision = decide(smoothed_stats, docker_service.get_current_replica_count())
    state.last_decision = decision

    if decision.action == Action.RESTART:
        # Own back-off, not the scale-action cooldown (see app/restart_backoff.py).
        blocked = (now - state.last_restart_time) < restart_backoff_seconds(state.restart_count)
    elif decision.action != Action.NONE:
        blocked = (now - state.last_action_time) < settings.cooldown_seconds
    else:
        blocked = False

    acted = False
    if decision.action != Action.NONE and not blocked:
        acted = _execute(decision, base.name)
        if acted:
            if decision.action == Action.RESTART:
                state.last_restart_time = now
                state.restart_count += 1
                # Pre-restart metrics are meaningless for smoothing the
                # container's behavior after it comes back up.
                _cpu_window.reset()
            else:
                state.last_action_time = now
    elif decision.action != Action.NONE and blocked:
        log.debug("Decision %s skipped — cooldown/backoff active", decision.action)

    # Persisted regardless of which engine decided — this builds the
    # history RAG retrieval draws on, and feeds Phase 4's eval harness,
    # even during periods where the rule engine alone was deciding.
    # `acted` matters here: a SCALE_DOWN blocked by cooldown or the
    # min/max limits never changed anything, so it can't honestly be
    # judged SUCCESS/BACKFIRED later — save_decision marks those
    # NOT_EXECUTED instead of handing them to the eval harness.
    save_snapshot(smoothed_stats)
    save_decision(smoothed_stats, decision, acted=acted)
    label_pending_decisions(smoothed_stats.container_name, smoothed_stats)

    state.record(raw_stats, smoothed_stats, decision, acted)
    log.info(
        "Decision: action=%s severity=%s source=%s reason=%s (raw_cpu=%.1f%% smoothed_cpu=%.1f%%)",
        decision.action,
        decision.severity,
        decision.source,
        decision.reason,
        raw_stats.cpu_percent,
        smoothed_stats.cpu_percent,
    )


def _execute(decision: ScalingDecision, base_name: str) -> bool:
    if decision.action == Action.SCALE_UP:
        return docker_service.scale_up() is not None
    if decision.action == Action.SCALE_DOWN:
        return docker_service.scale_down() is not None
    if decision.action == Action.RESTART:
        return docker_service.restart_container(base_name)
    return False
