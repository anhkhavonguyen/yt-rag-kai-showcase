"""The provider layer's common parts: failures without provider text, the gate and the attempt counter."""

import asyncio

import pytest

from app.services.llm import base


# --- Failures ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", base.FAILURE_KINDS)
def test_a_failure_says_its_kind_type_and_status_only(kind):
    failure = base.ProviderFailure(kind, "RateLimitError", 429)

    assert (failure.kind, failure.error_type, failure.http_status) == (kind, "RateLimitError", 429)
    assert str(failure) == f"{kind} (RateLimitError, HTTP 429)"
    assert failure.args == (str(failure),)


def test_a_failure_without_a_status():
    assert str(base.ProviderFailure(base.TIMEOUT, "APITimeoutError")) == "timeout (APITimeoutError)"


def test_there_are_exactly_six_kinds():
    assert base.FAILURE_KINDS == ("not_configured", "busy", "quota", "timeout", "unavailable", "error")
    with pytest.raises(ValueError):
        base.ProviderFailure("overloaded", "SomeError")


# --- The gate --------------------------------------------------------------------------


def test_without_a_gate_a_retry_is_allowed_and_nothing_waits(monkeypatch):
    async def no_sleep(seconds):
        raise AssertionError("waited without a gate")

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    gate = base.current_gate()

    assert gate.allow_retry("openrouter:free") is True
    asyncio.run(gate.pace())
    assert gate.waited_ms == 0


def test_waiting_without_a_gate_isnt_remembered():
    base.current_gate().add_wait(5)

    assert base.current_gate().waited_ms == 0


def test_a_gate_holds_for_its_block_and_the_tasks_and_threads_started_in_it():
    gate = base.RequestGate()

    async def scenario():
        with base.use_gate(gate):
            in_task = await asyncio.create_task(asyncio.to_thread(base.current_gate))
        return in_task, base.current_gate()

    inside, after = asyncio.run(scenario())
    assert inside is gate
    assert after is not gate


def test_a_gate_adds_up_the_waiting():
    gate = base.RequestGate()
    gate.add_wait(12)
    gate.add_wait(0.25)
    gate.add_wait(-3)

    assert gate.waited_ms == 12_250


def test_no_retries():
    assert base.NoRetries().allow_retry("gemini-3.5-flash") is False


# --- Attempts ---------------------------------------------------------------------------


def test_attempts_are_counted_inside_the_block_only():
    base.report_attempts(1)
    with base.count_attempts() as attempts:
        base.report_attempts(2)
    base.report_attempts(1)

    assert (attempts.sent, attempts.retries) == (2, 1)
    assert base.Attempts().retries == 0
