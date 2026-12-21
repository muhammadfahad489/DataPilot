"""Optional OpenAI connection.

DataPilot works without it. When OPENAI_API_KEY is set, the model handles questions the
built-in engine cannot map, writes fuller answers from documents, and routes unclear
questions. Every call reports its token usage so cost can be tracked.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

log = logging.getLogger(__name__)

# US$ per 1 million tokens (input, output). Prices change: check
# https://openai.com/api/pricing and override with OPENAI_PRICE_IN / OPENAI_PRICE_OUT.
PRICES = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
}
DEFAULT_PRICE = (2.50, 10.00)  # unknown model: assume a large one, never under-count


class LLMError(RuntimeError):
    """The model could not be reached or returned an error."""


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: Usage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cost_usd = round(self.cost_usd + other.cost_usd, 6)


def price_for(model: str) -> tuple[float, float]:
    custom_in, custom_out = os.getenv("OPENAI_PRICE_IN"), os.getenv("OPENAI_PRICE_OUT")
    if custom_in and custom_out:
        return float(custom_in), float(custom_out)
    for name in sorted(PRICES, key=len, reverse=True):  # "gpt-4o-mini-2024..." -> gpt-4o-mini
        if model.startswith(name):
            return PRICES[name]
    return DEFAULT_PRICE


def cost_of(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    price_in, price_out = price_for(model)
    return round((prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000, 6)


class LLM:
    """Interface used by the rest of the app. `complete` returns (text, usage)."""

    model = "none"

    @property
    def available(self) -> bool:
        return False

    def complete(self, system: str, user: str, *, max_tokens: int = 600) -> tuple[str, Usage]:
        raise LLMError("No language model is configured (set OPENAI_API_KEY to enable one).")


class OpenAILLM(LLM):
    def __init__(self, api_key: str, model: str = "gpt-4o-mini", timeout_s: float = 30.0):
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover
            raise LLMError("The 'openai' package is not installed.") from exc
        self.model = model
        self._client = OpenAI(api_key=api_key, timeout=timeout_s, max_retries=2)

    @property
    def available(self) -> bool:
        return True

    def complete(self, system: str, user: str, *, max_tokens: int = 600) -> tuple[str, Usage]:
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
            )
        except Exception as exc:  # openai raises many subclasses; never leak the key
            log.warning("OpenAI call failed: %s", type(exc).__name__)
            raise LLMError(f"The AI model could not be reached ({type(exc).__name__}).") from None
        text = (response.choices[0].message.content or "").strip()
        usage = Usage()
        if response.usage:
            usage = Usage(response.usage.prompt_tokens, response.usage.completion_tokens,
                          cost_of(self.model, response.usage.prompt_tokens,
                                  response.usage.completion_tokens))
        return text, usage


def build_llm(api_key: str | None, model: str, timeout_s: float) -> LLM:
    if not api_key:
        return LLM()
    try:
        return OpenAILLM(api_key, model, timeout_s)
    except LLMError as exc:
        log.warning("%s Continuing without a language model.", exc)
        return LLM()
