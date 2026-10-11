"""A rate limit must not look like a quiet night.

    HTTP 429: This request would exceed your account's rate limit.

The retry schedule was 2**attempt — 1s, 2s, 4s, then give up and return an
empty candidate list. A rate-limit window is typically a minute, so all three
attempts burned inside seven seconds, every chunk of the VOD failed the same
way, and the run finished reporting zero cards.

Zero cards is exactly what a genuinely quiet stream produces. At 3am nobody is
awake to tell the difference, and the morning looks identical either way —
the same failure shape as every other bug found on this desk.

Two changes:
  * rate limits back off 15s / 45s / 90s instead of 1s / 2s / 4s, and honour
    the provider's own retry-after when the error carries one
  * exhausting the retries on a 429 RAISES rather than returning [], so the
    run stops with one clear line
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from quotes import (  # noqa: E402
    QuoteModelError,
    RateLimited,
    backoff_seconds,
    is_rate_limit,
    retry_after_seconds,
)

REAL_429 = ("Error code: 429 - {'type': 'error', 'error': {'type': "
            "'rate_limit_error', 'message': \"This request would exceed your "
            "account's rate limit. Please try again later.\"}}")


def test_the_real_error_text_is_recognised():
    assert is_rate_limit(REAL_429)


@pytest.mark.parametrize("detail", [
    "HTTP 429: too many requests",
    "rate_limit_error",
    "Rate limit exceeded, slow down",
])
def test_rate_limit_shapes(detail):
    assert is_rate_limit(detail)


def test_an_ordinary_error_is_not_a_rate_limit():
    assert not is_rate_limit("ConnectionError: connection reset by peer")
    assert not is_rate_limit("500 internal server error")


def test_rate_limits_wait_long_enough_to_outlast_the_window():
    """THE regression: 1s/2s/4s all failed inside the same minute."""
    waits = [backoff_seconds(REAL_429, i) for i in range(3)]
    assert sum(waits) >= 60, f"total backoff {sum(waits)}s is inside one window"
    assert waits[0] >= 10


def test_ordinary_errors_keep_the_fast_backoff():
    """A dropped connection should retry quickly, not sit for 15 seconds."""
    waits = [backoff_seconds("ConnectionError", i) for i in range(3)]
    assert waits == [1.0, 2.0, 4.0]


def test_the_providers_own_retry_after_wins():
    detail = "429 rate_limit_error retry-after: 30"
    assert retry_after_seconds(detail) == 30.0
    assert 30.0 <= backoff_seconds(detail, 0) <= 32.0


def test_an_absurd_retry_after_is_capped():
    """A provider asking for an hour must not hang the night."""
    detail = "429 rate_limit_error retry-after: 3600"
    assert backoff_seconds(detail, 0) <= 120.0


def test_no_retry_after_falls_back_to_the_schedule():
    assert retry_after_seconds(REAL_429) is None
    assert backoff_seconds(REAL_429, 0) == 15.0


def test_rate_limited_is_a_quote_model_error():
    """So existing callers that stop on QuoteModelError also stop on this."""
    assert issubclass(RateLimited, QuoteModelError)


def test_exhausting_retries_on_429_raises_rather_than_returning_empty(monkeypatch):
    """An empty list means 'nothing worth quoting'. This is not that."""
    import quotes

    calls = []

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            calls.append(1)
            raise RuntimeError(REAL_429)

    class FakeChat:
        completions = FakeCompletions()

    class FakeClient:
        chat = FakeChat()

    import openai

    monkeypatch.setattr(quotes.time, "sleep", lambda s: None)
    # OpenAI is imported INSIDE the function, so the module attribute is what
    # the call resolves against, not anything on `quotes`.
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: FakeClient())

    with pytest.raises(RateLimited):
        quotes.propose_candidates_openai(
            prompt="p", api_key="k", model="m", limit=3, max_retries=3)
    assert len(calls) == 3, "it gave up without using its retries"


def test_the_retry_loop_actually_uses_the_rate_limit_backoff(monkeypatch):
    """Through the loop, not the helper.

    An earlier version of this file tested backoff_seconds() alone and PASSED
    with the old 2**attempt schedule restored in the loop — the helper was
    correct and unused. This asserts on what the loop really sleeps for.
    """
    import openai

    import quotes

    slept: list[float] = []

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            raise RuntimeError(REAL_429)

    class FakeChat:
        completions = FakeCompletions()

    class FakeClient:
        chat = FakeChat()

    monkeypatch.setattr(quotes.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: FakeClient())

    with pytest.raises(RateLimited):
        quotes.propose_candidates_openai(
            prompt="p", api_key="k", model="m", limit=3, max_retries=3)

    assert sum(slept) >= 60, (
        f"the loop slept {sum(slept)}s in total — still inside one rate-limit "
        "window, so all three retries fail together")


def test_a_transient_error_still_returns_empty(monkeypatch):
    """Only rate limits raise. A flaky connection keeps the old behaviour."""
    import quotes

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            raise RuntimeError("ConnectionError: reset by peer")

    class FakeChat:
        completions = FakeCompletions()

    class FakeClient:
        chat = FakeChat()

    import openai

    monkeypatch.setattr(quotes.time, "sleep", lambda s: None)
    # OpenAI is imported INSIDE the function, so the module attribute is what
    # the call resolves against, not anything on `quotes`.
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: FakeClient())

    assert quotes.propose_candidates_openai(
        prompt="p", api_key="k", model="m", limit=3, max_retries=2) == []
