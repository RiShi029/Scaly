import pytest

from app import llm_service
from app.config import settings
from app.models import Action


def _stats():
    from app.models import ContainerStats

    return ContainerStats(
        container_id="abc123",
        container_name="target-app-1",
        status="running",
        cpu_percent=85.0,
        memory_percent=40.0,
        memory_used_bytes=100,
        memory_limit_bytes=1000,
        timestamp=0.0,
    )


@pytest.fixture(autouse=True)
def _reset_stats_and_key(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    llm_service.LLM_STATS.__init__()
    yield


VALID_JSON = """```json
{
  "action": "SCALE_UP",
  "reason": "CPU is high",
  "severity": "HIGH",
  "summary": "scale up now",
  "fix_plan": ["start a replica", "watch cpu"]
}
```"""

INVALID_JSON = "I think you should scale up, but here's no JSON."

BAD_ENUM_JSON = """{
  "action": "SCALE_SIDEWAYS",
  "reason": "x",
  "severity": "HIGH",
  "summary": "y",
  "fix_plan": []
}"""


def test_parse_strips_markdown_fences_and_validates():
    decision = llm_service._parse(VALID_JSON)
    assert decision.action == Action.SCALE_UP
    assert decision.source == "AI"


def test_parse_raises_on_no_json():
    with pytest.raises(ValueError):
        llm_service._parse(INVALID_JSON)


def test_parse_raises_on_invalid_enum_value():
    with pytest.raises(Exception):  # pydantic ValidationError
        llm_service._parse(BAD_ENUM_JSON)


def test_analyze_returns_none_without_api_key(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    assert llm_service.analyze(_stats()) is None


def test_analyze_valid_first_try(monkeypatch):
    monkeypatch.setattr(llm_service, "_call_groq", lambda prompt: VALID_JSON)
    decision = llm_service.analyze(_stats())
    assert decision is not None
    assert decision.action == Action.SCALE_UP
    assert llm_service.LLM_STATS.valid_first_try == 1
    assert llm_service.LLM_STATS.valid_after_retry == 0


def test_analyze_retries_once_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def fake_call(prompt):
        calls["n"] += 1
        return INVALID_JSON if calls["n"] == 1 else VALID_JSON

    monkeypatch.setattr(llm_service, "_call_groq", fake_call)
    decision = llm_service.analyze(_stats())
    assert decision is not None
    assert calls["n"] == 2
    assert llm_service.LLM_STATS.valid_after_retry == 1


def test_analyze_gives_up_after_one_retry(monkeypatch):
    monkeypatch.setattr(llm_service, "_call_groq", lambda prompt: INVALID_JSON)
    decision = llm_service.analyze(_stats())
    assert decision is None
    assert llm_service.LLM_STATS.invalid_fallback == 1


def test_analyze_handles_http_failure(monkeypatch):
    monkeypatch.setattr(llm_service, "_call_groq", lambda prompt: None)
    decision = llm_service.analyze(_stats())
    assert decision is None
    assert llm_service.LLM_STATS.http_error_fallback == 1


def test_decide_falls_back_to_rules_when_llm_unavailable(monkeypatch):
    from app.decision_engine import decide

    monkeypatch.setattr(settings, "groq_api_key", "")
    decision = decide(_stats())
    assert decision.source == "RULE"
    assert decision.action == Action.SCALE_UP  # CPU 85% in _stats()


def test_decide_uses_ai_decision_when_valid(monkeypatch):
    from app.decision_engine import decide

    monkeypatch.setattr(llm_service, "_call_groq", lambda prompt: VALID_JSON)
    decision = decide(_stats())
    assert decision.source == "AI"
