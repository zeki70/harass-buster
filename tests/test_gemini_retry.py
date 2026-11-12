"""GeminiClassifier: short retries within a time budget, then fallback models. No network."""

from __future__ import annotations

import httpx
import pytest
from google.genai import errors

from server.analysis.classifier import GeminiClassifier, Judgement, RetryPolicy

SEGMENTS = [{"id": 0, "speaker": "A", "start_ms": 0, "end_ms": 1000, "text": "テスト"}]
ROLES = {"A": "上司", "B": "部下"}
OK_JSON = '{"items": [{"segment_id": 0, "level": 1}]}'


def api_error(code: int) -> errors.APIError:
    return errors.APIError(code, {"error": {"code": code, "message": "x", "status": "X"}})


class FakeResponse:
    parsed = None
    text = OK_JSON


class FakeModels:
    """script: model name -> list of outcomes (an exception code, or "ok"); the last one repeats."""

    def __init__(self, script: dict[str, list]) -> None:
        self.script = script
        self.calls: list[str] = []

    def generate_content(self, model: str, contents: str, config) -> FakeResponse:
        self.calls.append(model)
        outcomes = self.script[model]
        outcome = outcomes[min(len([c for c in self.calls if c == model]) - 1, len(outcomes) - 1)]
        if outcome == "timeout":
            raise httpx.ReadTimeout("no answer")
        if outcome != "ok":
            raise api_error(outcome)
        return FakeResponse()


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


def make(script, fallbacks=("fb1", "fb2"), policy=None):
    models = FakeModels(script)
    clock = FakeClock()
    clf = GeminiClassifier(
        model="main",
        fallback_models=list(fallbacks),
        policy=policy or RetryPolicy(primary_budget_s=60, fallback_budget_s=30, base_s=5, max_s=15, jitter_s=0),
        client=type("C", (), {"models": models})(),
        clock=clock.time,
        sleep=clock.sleep,
    )
    return clf, models, clock


def test_success_first_try_uses_primary():
    clf, models, clock = make({"main": ["ok"]})
    assert isinstance(clf.classify(SEGMENTS, ROLES), Judgement)
    assert models.calls == ["main"]
    assert clf.name == "gemini:main"
    assert clock.sleeps == []


def test_waits_stay_short():
    clf, models, clock = make({"main": [503, 503, 503, 503, "ok"]})
    clf.classify(SEGMENTS, ROLES)
    assert models.calls == ["main"] * 5
    assert max(clock.sleeps) <= 15
    assert clock.sleeps[0] == 5


def test_keeps_retrying_until_budget_then_falls_back():
    clf, models, clock = make({"main": [503], "fb1": ["ok"]})
    clf.classify(SEGMENTS, ROLES)
    main_calls = models.calls.count("main")
    assert main_calls >= 5  # many short tries, not 5 long ones
    assert models.calls[-1] == "fb1"
    assert clf.name == "gemini:fb1"  # analysis records the model actually used


def test_second_fallback_when_first_also_busy():
    clf, models, _ = make({"main": [503], "fb1": [429], "fb2": ["ok"]})
    clf.classify(SEGMENTS, ROLES)
    assert models.calls[-1] == "fb2"
    assert clf.name == "gemini:fb2"


def test_model_gone_skips_to_fallback_immediately():
    clf, models, clock = make({"main": [404], "fb1": ["ok"]})
    clf.classify(SEGMENTS, ROLES)
    assert models.calls == ["main", "fb1"]
    assert clock.sleeps == []


def test_bad_request_is_not_retried():
    clf, models, _ = make({"main": [400], "fb1": ["ok"]})
    with pytest.raises(errors.APIError):
        clf.classify(SEGMENTS, ROLES)
    assert models.calls == ["main"]


def test_all_busy_raises_last_error():
    clf, models, clock = make({"main": [503], "fb1": [503], "fb2": [503]})
    with pytest.raises(errors.APIError) as exc:
        clf.classify(SEGMENTS, ROLES)
    assert exc.value.code == 503
    assert clock.now <= 60 + 30 + 30 + 15  # bounded total time


def test_no_fallbacks_configured():
    clf, models, _ = make({"main": [503]}, fallbacks=())
    with pytest.raises(errors.APIError):
        clf.classify(SEGMENTS, ROLES)
    assert set(models.calls) == {"main"}


def test_progress_reports_retry_and_switch():
    clf, _, _ = make({"main": [503, 503], "fb1": ["ok"]},
                     policy=RetryPolicy(primary_budget_s=8, fallback_budget_s=30, base_s=5, max_s=15, jitter_s=0))
    stages: list[str] = []
    clf.classify(SEGMENTS, ROLES, progress=lambda stage, frac: stages.append(stage))
    assert any("混雑" in s and "再試行" in s for s in stages)
    assert any("予備" in s and "fb1" in s for s in stages)


def test_timeout_is_retried_like_busy():
    clf, models, _ = make({"main": ["timeout", "ok"]})
    clf.classify(SEGMENTS, ROLES)
    assert models.calls == ["main", "main"]
    assert clf.name == "gemini:main"


def test_hanging_model_falls_back():
    clf, models, _ = make({"main": ["timeout"], "fb1": ["ok"]})
    clf.classify(SEGMENTS, ROLES)
    assert models.calls[-1] == "fb1"


def test_all_timeouts_raise_readable_error():
    clf, _, _ = make({"main": ["timeout"], "fb1": ["timeout"], "fb2": ["timeout"]})
    with pytest.raises(httpx.TimeoutException):
        clf.classify(SEGMENTS, ROLES)


def test_request_timeout_from_env(monkeypatch):
    from server.analysis import classifier

    monkeypatch.setenv("GEMINI_TIMEOUT_S", "30")
    assert classifier.request_timeout_s() == 30
    monkeypatch.setenv("GEMINI_TIMEOUT_S", "abc")
    assert classifier.request_timeout_s() == classifier.DEFAULT_REQUEST_TIMEOUT_S
    monkeypatch.delenv("GEMINI_TIMEOUT_S")
    assert classifier.request_timeout_s() == classifier.DEFAULT_REQUEST_TIMEOUT_S


def test_fallback_models_from_env(monkeypatch):
    from server.analysis import classifier

    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", " x-1 , ,x-2 ")
    assert classifier.fallback_models_from_env() == ["x-1", "x-2"]
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "")
    assert classifier.fallback_models_from_env() == []
    monkeypatch.delenv("GEMINI_FALLBACK_MODELS")
    assert classifier.fallback_models_from_env() == list(classifier.DEFAULT_FALLBACK_MODELS)
