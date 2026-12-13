"""Per-task token and cost accounting without bundled model price claims."""

from __future__ import annotations

import threading
import time
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class ModelPrice:
    input_per_million: float
    output_per_million: float
    currency: str = "USD"

    def __post_init__(self) -> None:
        if not all(math.isfinite(rate) and rate >= 0 for rate in (self.input_per_million, self.output_per_million)):
            raise ValueError("model prices must be finite and nonnegative")
        if self.currency.upper() not in {"USD", "CNY", "RMB"}:
            raise ValueError("currency must be USD or CNY")
        object.__setattr__(self, "currency", "CNY" if self.currency.upper() == "RMB" else self.currency.upper())


def price_from_config(value: Any) -> Optional[ModelPrice]:
    if value is None:
        return None
    if isinstance(value, ModelPrice):
        return value
    if not isinstance(value, Mapping):
        raise ValueError("price config must be a ModelPrice or mapping")
    if not ("input_per_million" in value or "input" in value) or not ("output_per_million" in value or "output" in value):
        return None
    return ModelPrice(
        input_per_million=float(value.get("input_per_million", value.get("input", 0))),
        output_per_million=float(value.get("output_per_million", value.get("output", 0))),
        currency=str(value.get("currency", "USD")),
    )


def _field(value: Any, *names: str) -> Any:
    for name in names:
        if isinstance(value, Mapping) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    return None


def _usage_from_response(response: Any) -> Optional[tuple[int, int, Optional[int]]]:
    usage = _field(response, "usage")
    if usage is None:
        return None
    input_tokens = _field(usage, "prompt_tokens", "input_tokens")
    output_tokens = _field(usage, "completion_tokens", "output_tokens")
    cached_tokens = _field(usage, "cached_tokens", "cache_read_input_tokens", "prompt_cache_hit_tokens")
    prompt_details = _field(usage, "prompt_tokens_details", "input_tokens_details")
    if cached_tokens is None:
        cached_tokens = _field(prompt_details, "cached_tokens", "cache_read_tokens")
    try:
        if input_tokens is None or output_tokens is None:
            return None
        input_count = max(0, int(input_tokens))
        output_count = max(0, int(output_tokens))
        cached_count = max(0, int(cached_tokens)) if cached_tokens is not None else None
        return input_count, output_count, cached_count
    except (TypeError, ValueError):
        return None


def response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    choices = _field(response, "choices")
    if choices:
        choice = choices[0]
        message = _field(choice, "message")
        content = _field(message, "content", "text")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(str(_field(part, "text") or "") for part in content)
    output = _field(response, "output_text", "content", "text")
    if isinstance(output, str):
        return output
    raise TypeError("model client must return text or an OpenAI-compatible completion response")


@dataclass
class UsageSnapshot:
    task_id: str
    request_count: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    actual_usage_requests: int = 0
    estimated_usage_requests: int = 0
    cached_token_count: Optional[int] = 0
    cache_hit_count: int = 0
    cache_miss_count: int = 0
    image_count: int = 0
    elapsed_seconds: float = 0.0
    cost: Optional[float] = None
    currency: Optional[str] = None
    cost_is_estimate: Optional[bool] = None
    cost_unknown_reason: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "request_count": self.request_count,
            "successful_requests": self.successful_requests,
            "failed_requests": self.failed_requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "usage_source": "mixed" if self.actual_usage_requests and self.estimated_usage_requests else (
                "provider" if self.actual_usage_requests else "estimated" if self.estimated_usage_requests else "none"
            ),
            "actual_usage_requests": self.actual_usage_requests,
            "estimated_usage_requests": self.estimated_usage_requests,
            "cached_token_count": self.cached_token_count,
            "cache_hit_count": self.cache_hit_count,
            "cache_miss_count": self.cache_miss_count,
            "image_count": self.image_count,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "cost": round(self.cost, 8) if self.cost is not None else None,
            "currency": self.currency,
            "cost_is_estimate": self.cost_is_estimate,
            "cost_unknown_reason": self.cost_unknown_reason,
        }


class UsageTracker:
    """Thread-safe usage tracker owned by one generation task."""

    def __init__(
        self,
        *,
        task_id: Optional[str] = None,
        model: str = "",
        prices: Optional[Mapping[str, Any]] = None,
        default_price: Any = None,
        token_estimator: Any = None,
    ) -> None:
        self.task_id = task_id if task_id is not None else uuid.uuid4().hex
        self.model = model
        self.prices = dict(prices or {})
        self.default_price = price_from_config(default_price)
        self.token_estimator = token_estimator or (lambda text: max(1, (len(text) + 3) // 4) if text else 0)
        self._start = time.monotonic()
        self._lock = threading.RLock()
        self._snapshot = UsageSnapshot(task_id=self.task_id)
        self._price = price_from_config(self.prices.get(model)) or self.default_price
        self._recalculate_cost()

    def start_request(self, image_count: int = 0) -> float:
        with self._lock:
            self._snapshot.request_count += 1
            self._snapshot.image_count += max(0, image_count)
        return time.monotonic()

    def record_success(self, response: Any, prompt: str, *, started_at: float, cache_hit: bool = False) -> str:
        output = response_text(response)
        provider_usage = _usage_from_response(response)
        with self._lock:
            self._snapshot.successful_requests += 1
            if cache_hit:
                self._snapshot.cache_hit_count += 1
            else:
                self._snapshot.cache_miss_count += 1
            if provider_usage is None:
                self._snapshot.cached_token_count = None
                input_tokens = int(self.token_estimator(prompt))
                output_tokens = int(self.token_estimator(output))
                self._snapshot.estimated_usage_requests += 1
            else:
                input_tokens, output_tokens, cached = provider_usage
                self._snapshot.actual_usage_requests += 1
                if cached is None:
                    self._snapshot.cached_token_count = None
                elif self._snapshot.cached_token_count is not None:
                    self._snapshot.cached_token_count += cached
            self._snapshot.input_tokens += input_tokens
            self._snapshot.output_tokens += output_tokens
            self._snapshot.elapsed_seconds += max(0.0, time.monotonic() - started_at)
            self._recalculate_cost()
        return output

    def record_failure(self, *, started_at: float, prompt: str = "", image_count: int = 0) -> None:
        with self._lock:
            self._snapshot.failed_requests += 1
            self._snapshot.cached_token_count = None
            self._snapshot.cache_miss_count += 1
            self._snapshot.elapsed_seconds += max(0.0, time.monotonic() - started_at)
            # A failed call has no authoritative usage. Estimate prompt tokens
            # only for transparent approximate cost accounting.
            self._snapshot.input_tokens += int(self.token_estimator(prompt))
            self._snapshot.estimated_usage_requests += 1
            self._recalculate_cost()

    def record_cache_hit(self) -> None:
        with self._lock:
            self._snapshot.cache_hit_count += 1

    def snapshot(self) -> UsageSnapshot:
        with self._lock:
            current = UsageSnapshot(**self._snapshot.__dict__)
            current.elapsed_seconds += max(0.0, time.monotonic() - self._start - current.elapsed_seconds)
            return current

    def _recalculate_cost(self) -> None:
        if self._price is None:
            self._snapshot.cost = None
            self._snapshot.currency = None
            self._snapshot.cost_is_estimate = None
            self._snapshot.cost_unknown_reason = "未配置该模型价格；费用未知"
            return
        self._snapshot.currency = self._price.currency
        self._snapshot.cost = (
            self._snapshot.input_tokens * self._price.input_per_million
            + self._snapshot.output_tokens * self._price.output_per_million
        ) / 1_000_000
        self._snapshot.cost_is_estimate = self._snapshot.estimated_usage_requests > 0
        self._snapshot.cost_unknown_reason = None
