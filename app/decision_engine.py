"""Rule-based scaling decisions.

This is the baseline/fallback engine. Phase 2 adds an LLM-backed engine
that produces the same ScalingDecision schema; the eval harness later
compares the two against each other.
"""

import logging

from app.config import settings
from app.models import Action, ContainerStats, ScalingDecision, Severity

log = logging.getLogger("scaly.decision")


def decide(stats: ContainerStats, replica_count: int | None = None) -> ScalingDecision:
    """LLM first (if configured), rule engine as the guaranteed fallback.

    `replica_count` (current fleet size) is passed through to the LLM
    prompt so it doesn't suggest SCALE_DOWN at the minimum or SCALE_UP at
    the maximum — the rule engine already enforces those limits itself
    via docker_service, but the LLM path had no way to know them. It's
    an explicit parameter rather than a live docker_service call so this
    module (and its tests) never need a real Docker daemon.

    Imported lazily to avoid a hard dependency on httpx/the Groq client
    (and the memory store) for anyone who only wants the rule engine.
    """
    if settings.groq_api_key:
        from app.evaluation_service import shadow_compare
        from app.llm_service import analyze
        from app.memory_service import get_similar_context

        history_context = get_similar_context(stats)
        ai_decision = analyze(stats, history_context, replica_count)
        if ai_decision is not None:
            shadow_compare(stats, ai_decision, replica_count)
            return ai_decision
        log.info("Falling back to rule engine for %s", stats.container_name)

    return rule_based_decision(stats, replica_count)


def rule_based_decision(
    stats: ContainerStats, replica_count: int | None = None
) -> ScalingDecision:
    """`replica_count` lets the rule engine stop proposing an action it can
    never execute — e.g. SCALE_DOWN at the minimum — which otherwise wastes a
    decision cycle and, via `shadow_compare`, shows up as a false
    disagreement with an AI that correctly said NONE in the same spot.
    """
    if stats.status in ("exited", "dead"):
        return ScalingDecision(
            action=Action.RESTART,
            reason=f"Container status is '{stats.status}'",
            severity=Severity.HIGH,
            summary="Container is down — restarting",
            fix_plan=[
                "Capture current logs before restart",
                "Restart the container",
                "Watch logs for 60s after restart",
            ],
            source="RULE",
        )

    at_max = replica_count is not None and replica_count >= settings.max_containers
    at_min = replica_count is not None and replica_count <= settings.min_containers

    if stats.cpu_percent > settings.cpu_threshold:
        if at_max:
            return ScalingDecision(
                action=Action.NONE,
                reason=f"CPU at {stats.cpu_percent:.1f}% but already at the maximum ({settings.max_containers}) replicas",
                severity=Severity.LOW,
                summary="At max capacity — can't scale up further",
                fix_plan=["Continue monitoring", "Raise max_containers if load persists"],
                source="RULE",
            )
        return ScalingDecision(
            action=Action.SCALE_UP,
            reason=f"CPU at {stats.cpu_percent:.1f}% exceeds {settings.cpu_threshold}% threshold",
            severity=Severity.HIGH if stats.cpu_percent > 85 else Severity.MEDIUM,
            summary="CPU pressure — scaling up",
            fix_plan=["Start one additional replica", "Monitor CPU for 2 minutes"],
            source="RULE",
        )

    if stats.memory_percent > settings.memory_threshold:
        if at_max:
            return ScalingDecision(
                action=Action.NONE,
                reason=f"Memory at {stats.memory_percent:.1f}% but already at the maximum ({settings.max_containers}) replicas",
                severity=Severity.LOW,
                summary="At max capacity — can't scale up further",
                fix_plan=["Continue monitoring", "Raise max_containers if load persists"],
                source="RULE",
            )
        return ScalingDecision(
            action=Action.SCALE_UP,
            reason=f"Memory at {stats.memory_percent:.1f}% exceeds {settings.memory_threshold}% threshold",
            severity=Severity.HIGH,
            summary="Memory pressure — scaling up",
            fix_plan=["Start one additional replica", "Check for memory leak indicators"],
            source="RULE",
        )

    if (
        stats.cpu_percent < settings.cpu_low_threshold
        and stats.memory_percent < settings.memory_low_threshold
    ):
        if at_min:
            return ScalingDecision(
                action=Action.NONE,
                reason=f"CPU {stats.cpu_percent:.1f}% and memory {stats.memory_percent:.1f}% are low, but already at the minimum ({settings.min_containers}) replicas",
                severity=Severity.LOW,
                summary="At min capacity — nothing to scale down",
                fix_plan=["Continue monitoring"],
                source="RULE",
            )
        return ScalingDecision(
            action=Action.SCALE_DOWN,
            reason=(
                f"CPU {stats.cpu_percent:.1f}% and memory {stats.memory_percent:.1f}% "
                "both below thresholds"
            ),
            severity=Severity.LOW,
            summary="Low utilisation — scaling down",
            fix_plan=["Remove the newest replica", "Verify remaining replicas absorb traffic"],
            source="RULE",
        )

    return ScalingDecision(
        action=Action.NONE,
        reason=f"CPU {stats.cpu_percent:.1f}%, memory {stats.memory_percent:.1f}% — within bounds",
        severity=Severity.LOW,
        summary="System healthy — no action required",
        fix_plan=["Continue monitoring"],
        source="RULE",
    )
