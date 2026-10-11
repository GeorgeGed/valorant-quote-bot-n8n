"""Cost control for the quote model.

The Anthropic balance ran dry mid-run once already. That is a product failure,
not an accident: nothing in the pipeline knew what a run would cost before
starting it, and nothing stopped it part-way.

This module gives the worker three things:

  1. An ESTIMATE before a run starts, so an expensive VOD can be refused.
  2. A LEDGER of real token usage, persisted across runs.
  3. A BUDGET that halts the run cleanly when the cap is reached, marking the
     VOD incomplete so it is retried tomorrow rather than lost.

Prices are per million tokens and live in one dict — they change, and a stale
constant buried in a function is how a budget quietly becomes wrong.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("vqd.budget")

# USD per million tokens, input/output. Update when the provider changes them.
PRICES: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-opus-4-1": (15.00, 75.00),
    "gpt-4o-2024-08-06": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
}
DEFAULT_PRICE = (3.00, 15.00)


def price_for(model: str) -> tuple[float, float]:
    for known, price in PRICES.items():
        if model.startswith(known):
            return price
    log.warning("no price known for model %r; assuming Sonnet rates", model)
    return DEFAULT_PRICE


class BudgetExceeded(RuntimeError):
    """The run hit its spend cap. Raised so work stops cleanly mid-VOD."""


@dataclass
class Ledger:
    """Append-only record of model spend, kept on disk between runs."""

    path: Path
    daily_cap_usd: float = 5.0
    run_cap_usd: float = 2.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _load(self) -> dict:
        if not self.path.exists():
            return {"entries": []}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log.warning("ledger unreadable; starting a fresh one")
            return {"entries": []}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
            tmp_name = ""
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    @contextmanager
    def _transaction(self):
        """One cross-process read/modify/write transaction."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        with self._lock, lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = self._load()
                yield data
                self._save(data)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def record(
        self, model: str, input_tokens: int, output_tokens: int, run_id: str = ""
    ) -> float:
        """Log one call's usage. Returns its cost in USD."""
        in_price, out_price = price_for(model)
        cost = (input_tokens / 1e6) * in_price + (output_tokens / 1e6) * out_price
        with self._transaction() as data:
            data["entries"].append(
                {
                    "at": datetime.now(timezone.utc).isoformat(),
                    "model": model,
                    "inputTokens": input_tokens,
                    "outputTokens": output_tokens,
                    "costUsd": round(cost, 6),
                    "runId": run_id,
                }
            )
        return cost

    def record_cost(self, model: str, cost_usd: float,
                    kind: str = "model", run_id: str = "") -> float:
        """Record provider-billed usage that is not expressed as text tokens."""
        cost = round(float(cost_usd), 6)
        with self._transaction() as data:
            data["entries"].append({
                "at": datetime.now(timezone.utc).isoformat(),
                "model": model,
                "inputTokens": 0,
                "outputTokens": 0,
                "costUsd": cost,
                "kind": kind,
                "runId": run_id,
            })
        return cost

    def spent_today(self) -> float:
        today = datetime.now(timezone.utc).date().isoformat()
        return sum(
            e["costUsd"]
            for e in self._load().get("entries", [])
            if e.get("at", "").startswith(today)
        )

    def spent_on_run(self, run_id: str) -> float:
        return sum(
            e["costUsd"]
            for e in self._load().get("entries", [])
            if e.get("runId") == run_id
        )

    def check(self, run_id: str = "", additional_cost_usd: float = 0.0) -> None:
        """Raise before a known next call would cross either cap."""
        additional = max(0.0, float(additional_cost_usd))
        today = self.spent_today()
        if today >= self.daily_cap_usd or today + additional > self.daily_cap_usd:
            raise BudgetExceeded(
                f"daily cap reached: ${today:.2f} spent + ${additional:.2f} next "
                f"of ${self.daily_cap_usd:.2f}"
            )
        if run_id:
            run = self.spent_on_run(run_id)
            if run >= self.run_cap_usd or run + additional > self.run_cap_usd:
                raise BudgetExceeded(
                    f"run cap reached: ${run:.2f} spent + ${additional:.2f} next "
                    f"of ${self.run_cap_usd:.2f}"
                )

    def summary(self) -> dict:
        data = self._load().get("entries", [])
        today = datetime.now(timezone.utc).date().isoformat()
        todays = [e for e in data if e.get("at", "").startswith(today)]
        return {
            "todayUsd": round(sum(e["costUsd"] for e in todays), 4),
            "todayCalls": len(todays),
            "dailyCapUsd": self.daily_cap_usd,
            "allTimeUsd": round(sum(e["costUsd"] for e in data), 4),
            "allTimeCalls": len(data),
        }


def estimate_run_cost(
    word_count: int, model: str, proposals_per_window: int = 8
) -> dict:
    """Estimate a VOD's selection cost before committing to it.

    A transcript is sent in overlapping windows, so total input is roughly the
    word count plus the prompt, once per window, plus overlap. Rough is fine —
    the point is to catch a 10x surprise before it happens, not to be exact.
    """
    words_per_window = 1800  # matches the pipeline's window sizing
    windows = max(1, round(word_count / words_per_window))
    prompt_tokens = 2600  # the editorial prompt, measured
    transcript_tokens = int(word_count * 1.35)  # ~1.35 tokens per English word
    overlap_factor = 1.15

    input_tokens = int((prompt_tokens * windows) + transcript_tokens * overlap_factor)
    output_tokens = int(windows * proposals_per_window * 120)

    in_price, out_price = price_for(model)
    cost = (input_tokens / 1e6) * in_price + (output_tokens / 1e6) * out_price
    return {
        "windows": windows,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "estimatedUsd": round(cost, 4),
        "model": model,
    }


def default_ledger() -> Ledger:
    return Ledger(
        path=Path(os.environ.get("BUDGET_LEDGER_PATH", "data/model_spend.json")),
        daily_cap_usd=float(os.environ.get("DAILY_BUDGET_USD", "5.0")),
        run_cap_usd=float(os.environ.get("RUN_BUDGET_USD", "2.0")),
    )
