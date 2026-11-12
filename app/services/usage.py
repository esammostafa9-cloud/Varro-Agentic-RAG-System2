"""Tokens the models use, added up for each answer (shown under it) and for each day (in
Settings). Only counts, the provider and the model's name are kept, never any text.

Every chat model is built with a Recorder, so every call counts towards the day: answers,
search planning, summaries, task drafting and Agent mode's rounds. A Meter is passed with the
calls that make up one answer, so that answer can say what it cost.
"""

import logging
from datetime import date, timedelta

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from app import db

logger = logging.getLogger(__name__)
DAYS_SHOWN = 7


def _counts(response: LLMResult) -> tuple[int, int]:
    """Input and output tokens of one model call; (0, 0) when the provider didn't say."""
    sent = received = 0
    for generations in response.generations:
        for generation in generations:
            meta = getattr(getattr(generation, "message", None), "usage_metadata", None) or {}
            sent += int(meta.get("input_tokens") or 0)
            received += int(meta.get("output_tokens") or 0)
    if not sent and not received:
        reported = (response.llm_output or {}).get("token_usage") or {}
        sent = int(reported.get("prompt_tokens") or 0)
        received = int(reported.get("completion_tokens") or 0)
    return sent, received


class Meter(BaseCallbackHandler):
    """The tokens of the model calls made for one answer."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def on_llm_end(self, response: LLMResult, **kwargs) -> None:
        sent, received = _counts(response)
        self.calls += 1
        self.input_tokens += sent
        self.output_tokens += received

    def summary(self) -> dict | None:
        if not self.calls:
            return None
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


class Recorder(BaseCallbackHandler):
    """Built into each chat model: adds every call it makes to today's totals."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model

    def on_llm_end(self, response: LLMResult, **kwargs) -> None:
        try:
            record(self.provider, self.model, *_counts(response))
        except Exception as exc:  # counting must never cost an answer
            logger.warning("Could not record model usage (%s)", type(exc).__name__)


def record(provider: str, model: str, input_tokens: int, output_tokens: int, day: date | None = None) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO model_usage (day, provider, model, calls, input_tokens, output_tokens)
               VALUES (?, ?, ?, 1, ?, ?)
               ON CONFLICT (day, provider, model) DO UPDATE SET
                   calls = calls + 1,
                   input_tokens = input_tokens + excluded.input_tokens,
                   output_tokens = output_tokens + excluded.output_tokens""",
            ((day or date.today()).isoformat(), provider, model[:200], input_tokens, output_tokens),
        )


def summary(today: date | None = None) -> dict:
    """Today's totals, each of the last DAYS_SHOWN days, and each model over those days."""
    today = today or date.today()
    first = (today - timedelta(days=DAYS_SHOWN - 1)).isoformat()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT day, provider, model, calls, input_tokens, output_tokens FROM model_usage "
            "WHERE day >= ? AND day <= ? ORDER BY day",
            (first, today.isoformat()),
        ).fetchall()

    def total(selected) -> dict:
        return {
            "calls": sum(r["calls"] for r in selected),
            "input_tokens": sum(r["input_tokens"] for r in selected),
            "output_tokens": sum(r["output_tokens"] for r in selected),
        }

    days = []
    for back in range(DAYS_SHOWN - 1, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        days.append({"day": day, **total([r for r in rows if r["day"] == day])})
    models = sorted({(r["provider"], r["model"]) for r in rows})
    return {
        "today": days[-1],
        "days": days,
        "models": [
            {"provider": p, "model": m, **total([r for r in rows if (r["provider"], r["model"]) == (p, m)])}
            for p, m in models
        ],
    }
