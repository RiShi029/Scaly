"""Groq-backed scaling decisions.

Design goals (this is the part of the project meant to be defensible in
an interview, not just "call an LLM and hope"):

  1. The model is told the EXACT schema to return and nothing else.
  2. The response is validated against that same Pydantic model used by
     the rule engine — a decision from the LLM and a decision from the
     rule engine are indistinguishable to the rest of the system.
  3. On invalid/unparsable output, we re-prompt ONCE with the validation
     error included, then give up — the caller (`decision_engine.decide`)
     falls back to the rule engine. We never retry forever and we never
     accept output we can't validate.
  4. Every attempt is counted (`LLM_STATS`) so the eval harness (Phase 4)
     can report how often the model needed a retry or failed outright —
     that reliability number is itself a result worth showing.
"""

import json
import logging
import time

import httpx
from pydantic import ValidationError

from app.config import settings
from app.models import ContainerStats, ScalingDecision

log = logging.getLogger("scaly.llm")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

# Explicit timeouts — a hung Groq call must never stall the monitoring
# loop. (This is the exact failure mode found in the reference project
# this was modeled on: no timeout on the LLM HTTP client.)
_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)

SCHEMA_INSTRUCTIONS = """Respond with ONLY a single JSON object, no markdown fences, no prose
before or after it, matching exactly this shape:

{
  "action": "SCALE_UP" | "SCALE_DOWN" | "RESTART" | "NONE",
  "reason": "<one sentence explaining why>",
  "severity": "LOW" | "MEDIUM" | "HIGH",
  "summary": "<one sentence, human readable>",
  "fix_plan": ["<step 1>", "<step 2>", "<step 3>"]
}"""

DECISION_RULES = """Decision rules:
- SCALE_UP   -> CPU > 70% OR memory > 80% OR repeated ERROR/Exception/OOMKilled in logs
- SCALE_DOWN -> CPU < 25% AND memory < 40% AND no recent errors
- RESTART    -> status is 'exited'/'dead' OR OOMKilled in logs OR a crash-loop pattern
- NONE       -> everything healthy and stable
fix_plan should have 3-5 concrete, actionable steps for the chosen action."""

HISTORY_USAGE_INSTRUCTIONS = """
## How to use the historical context above
- CPU/memory climbing steadily across the similar past snapshots (not just the current
  reading)? Treat that trend as a reason to scale up proactively, even if the current
  reading alone is borderline.
- A SCALE_UP decision appears in the similar past decisions within the last few minutes?
  Prefer NONE over SCALE_DOWN even if current metrics look low — avoid undoing a recent
  scale-up before it's had time to help.
- Repeated SCALE_UP decisions in the history that didn't bring metrics down? Treat this
  as a sign of a different underlying problem and raise the severity.
- No similar history, or history that doesn't support an above pattern? Decide from the
  current metrics alone, same as always."""


class LlmStats:
    """Counts outcomes so the eval harness can report LLM reliability."""

    def __init__(self) -> None:
        self.valid_first_try = 0
        self.valid_after_retry = 0
        self.invalid_fallback = 0
        self.http_error_fallback = 0
        self.last_latency_ms: float | None = None

    def as_dict(self) -> dict:
        total = (
            self.valid_first_try
            + self.valid_after_retry
            + self.invalid_fallback
            + self.http_error_fallback
        )
        return {
            "valid_first_try": self.valid_first_try,
            "valid_after_retry": self.valid_after_retry,
            "invalid_fallback": self.invalid_fallback,
            "http_error_fallback": self.http_error_fallback,
            "total_calls": total,
            "schema_success_rate": (
                round((self.valid_first_try + self.valid_after_retry) / total, 3)
                if total
                else None
            ),
            "last_latency_ms": self.last_latency_ms,
        }


LLM_STATS = LlmStats()


def _build_prompt(
    stats: ContainerStats,
    history_context: str | None = None,
    replica_count: int | None = None,
) -> str:
    logs = stats.recent_logs or "(no logs available)"
    if len(logs) > 500:
        logs = "..." + logs[-500:]

    fleet_section = ""
    if replica_count is not None:
        fleet_section = (
            f"\n## Fleet state\n"
            f"- Current replicas: {replica_count} (min {settings.min_containers}, max {settings.max_containers})\n"
            f"- Already at the minimum? Choose NONE instead of SCALE_DOWN.\n"
            f"- Already at the maximum? Choose NONE instead of SCALE_UP.\n"
        )

    history_section = ""
    if history_context:
        history_section = (
            f"\n## Similar historical context (semantic search over past snapshots/decisions)\n"
            f"{history_context}\n{HISTORY_USAGE_INSTRUCTIONS}\n"
        )

    return f"""You are a senior DevOps engineer monitoring a containerized app.

## Current container metrics
- Container name : {stats.container_name}
- Status         : {stats.status}
- CPU usage      : {stats.cpu_percent:.1f}%
- Memory usage   : {stats.memory_percent:.1f}% ({stats.memory_used_bytes // (1024*1024)} MB / {stats.memory_limit_bytes // (1024*1024)} MB)
{fleet_section}
## Recent log tail
```
{logs}
```
{history_section}
## Your task
{DECISION_RULES}

{SCHEMA_INSTRUCTIONS}"""


def _call_groq(prompt: str) -> str | None:
    body = {
        "model": settings.groq_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 600,
    }
    try:
        start = time.monotonic()
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.post(
                GROQ_URL,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {settings.groq_api_key}",
                },
                json=body,
            )
            resp.raise_for_status()
        LLM_STATS.last_latency_ms = round((time.monotonic() - start) * 1000, 1)
        return resp.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError) as e:
        log.warning("Groq call failed: %s", e)
        return None


def _parse(raw: str) -> ScalingDecision:
    """Raises ValueError/ValidationError on anything that doesn't validate."""
    text = raw.strip()
    for fence in ("```json", "```"):
        text = text.replace(fence, "")
    text = text.strip()

    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("No JSON object found in model response")

    parsed = json.loads(text[start : end + 1])
    parsed["source"] = "AI"
    return ScalingDecision.model_validate(parsed)


def analyze(
    stats: ContainerStats,
    history_context: str | None = None,
    replica_count: int | None = None,
) -> ScalingDecision | None:
    """Returns a validated AI ScalingDecision, or None if the caller should
    fall back to the rule engine (no key, HTTP failure, or invalid output
    even after one retry).
    """
    if not settings.groq_api_key:
        return None

    prompt = _build_prompt(stats, history_context, replica_count)
    raw = _call_groq(prompt)
    if raw is None:
        LLM_STATS.http_error_fallback += 1
        return None

    try:
        decision = _parse(raw)
        LLM_STATS.valid_first_try += 1
        return decision
    except (ValueError, json.JSONDecodeError, ValidationError) as e:
        first_error_message = str(e)
        log.info("Groq response failed validation, retrying once: %s", first_error_message)

    retry_prompt = (
        prompt
        + f"\n\nYour previous response was invalid: {first_error_message}\n"
        "Return ONLY the corrected JSON object, nothing else."
    )
    raw_retry = _call_groq(retry_prompt)
    if raw_retry is None:
        LLM_STATS.http_error_fallback += 1
        return None

    try:
        decision = _parse(raw_retry)
        LLM_STATS.valid_after_retry += 1
        return decision
    except (ValueError, json.JSONDecodeError, ValidationError) as second_error:
        log.warning("Groq response invalid after retry, falling back to rules: %s", second_error)
        LLM_STATS.invalid_fallback += 1
        return None
