"""Phase 4: evaluating decisions after the fact.

Two independent things, both called "evaluation" in the roadmap:

  1. Shadow comparison — every time the LLM makes a decision, the rule
     engine is also run on the exact same stats (never acted on, just
     recorded) so we get a real AI-vs-rule-engine agreement rate instead
     of an anecdotal "it seemed fine."
  2. Outcome labeling — a decision saved to memory starts as "PENDING".
     `eval_lookahead_cycles` monitoring cycles later, it's judged against
     whatever the metrics looked like at that point: SUCCESS (healthy),
     BACKFIRED (still/again critical), or NEUTRAL (in between, no strong
     signal). This is deliberately a single deterministic rule, not a
     model call — the outcome label has to be something you can defend
     as "this is what 'it worked' means here," not another black box.
"""

import logging
from dataclasses import dataclass, field

from app.config import settings
from app.decision_engine import rule_based_decision
from app.memory_service import _decisions
from app.models import ContainerStats, ScalingDecision

log = logging.getLogger("scaly.eval")

OUTCOMES = ("SUCCESS", "NEUTRAL", "BACKFIRED")


@dataclass
class EvalStats:
    ai_decisions: int = 0
    agreements: int = 0
    disagreements: list[dict] = field(default_factory=list)
    outcomes: dict[str, int] = field(
        default_factory=lambda: {outcome: 0 for outcome in OUTCOMES}
    )

    @property
    def agreement_rate(self) -> float | None:
        if self.ai_decisions == 0:
            return None
        return round(self.agreements / self.ai_decisions, 4)

    def as_dict(self) -> dict:
        return {
            "ai_decisions": self.ai_decisions,
            "agreements": self.agreements,
            "agreement_rate": self.agreement_rate,
            "recent_disagreements": self.disagreements,
            "outcomes": self.outcomes,
        }


EVAL_STATS = EvalStats()


def shadow_compare(
    stats: ContainerStats, ai_decision: ScalingDecision, replica_count: int | None = None
) -> None:
    """Records whether the rule engine would have made the same call.

    Never affects the actual decision — this is pure bookkeeping for the
    `/eval-stats` agreement rate. `replica_count` is passed through so the
    rule engine doesn't get scored as "disagreeing" by proposing a
    SCALE_UP/SCALE_DOWN it could never execute at the fleet's current
    boundary — the same replica-awareness fix applied to the live decision.
    """
    rule_decision = rule_based_decision(stats, replica_count)
    EVAL_STATS.ai_decisions += 1
    if ai_decision.action == rule_decision.action:
        EVAL_STATS.agreements += 1
    else:
        EVAL_STATS.disagreements.append(
            {
                "container": stats.container_name,
                "cpu_percent": stats.cpu_percent,
                "memory_percent": stats.memory_percent,
                "ai_action": ai_decision.action.value,
                "ai_reason": ai_decision.reason,
                "rule_action": rule_decision.action.value,
            }
        )
        EVAL_STATS.disagreements = EVAL_STATS.disagreements[-20:]


def _label(cpu_percent: float, memory_percent: float) -> str:
    """Was the system healthy by the time we checked back?

    Deliberately ignores which action was taken: a decision's job is to
    get the system to a healthy state, and whether it did is the same
    question whether the action was SCALE_UP, SCALE_DOWN, RESTART, or
    NONE. A SCALE_DOWN that's immediately followed by critical metrics
    is exactly as "backfired" as a NONE that let critical metrics slide.
    """
    if cpu_percent >= settings.cpu_threshold or memory_percent >= settings.memory_threshold:
        return "BACKFIRED"
    if cpu_percent <= settings.cpu_low_threshold and memory_percent <= settings.memory_low_threshold:
        return "SUCCESS"
    return "NEUTRAL"


def label_pending_decisions(container: str, current_stats: ContainerStats) -> None:
    """Labels this container's decisions that are now old enough to judge.

    Called every monitoring cycle with the freshest (smoothed) stats —
    those stats are the "after" reading for any decision made at least
    `eval_lookahead_cycles` cycles ago.
    """
    lookahead_seconds = settings.eval_lookahead_cycles * settings.monitor_interval_seconds
    try:
        rows = _decisions.get(
            where={"$and": [{"container": container}, {"outcome": "PENDING"}]},
            include=["metadatas"],
        )
    except Exception:
        log.exception("Failed to fetch pending decisions for evaluation")
        return

    due_ids, due_metas = [], []
    for id_, meta in zip(rows["ids"], rows["metadatas"]):
        if current_stats.timestamp - meta["timestamp"] >= lookahead_seconds:
            due_ids.append(id_)
            due_metas.append(meta)
    if not due_ids:
        return

    label = _label(current_stats.cpu_percent, current_stats.memory_percent)
    for _ in due_ids:
        EVAL_STATS.outcomes[label] += 1
    new_metas = [{**meta, "outcome": label} for meta in due_metas]
    try:
        _decisions.update(ids=due_ids, metadatas=new_metas)
    except Exception:
        log.exception("Failed to persist decision outcomes")
