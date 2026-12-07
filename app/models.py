from enum import Enum

from pydantic import BaseModel, Field


class ContainerStats(BaseModel):
    container_id: str
    container_name: str
    status: str
    cpu_percent: float
    memory_percent: float
    memory_used_bytes: int
    memory_limit_bytes: int
    recent_logs: str = ""
    timestamp: float


class Action(str, Enum):
    SCALE_UP = "SCALE_UP"
    SCALE_DOWN = "SCALE_DOWN"
    RESTART = "RESTART"
    NONE = "NONE"


class Severity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ScalingDecision(BaseModel):
    """Strict schema both the rule engine and the LLM must produce.

    Phase 2 validates LLM output against this exact model and retries
    on failure before falling back to the rule engine.
    """

    action: Action
    reason: str
    severity: Severity
    summary: str
    fix_plan: list[str] = Field(default_factory=list)
    source: str = "RULE"  # "RULE" or "AI" — set by whoever produced the decision
