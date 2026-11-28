"""Client for the Ridgeline stock API (read-only), with timeout, retries and backoff.

A failure never raises to the caller: parts we could not look up come back as
UNAVAILABLE so the quote can carry on and be flagged for the specialist.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable

import httpx

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class StockReading:
    part_number: str
    status: str                      # "ok" | "not_found" | "unavailable"
    warehouses: dict[str, int] = field(default_factory=dict)
    as_of: datetime | None = None
    error: str | None = None

    @property
    def total(self) -> int:
        return sum(self.warehouses.values())


class StockClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 3.0,
        max_retries: int = 3,
        backoff_base_s: float = 0.5,
        backoff_max_s: float = 4.0,
        batch_size: int = 50,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self.batch_size = batch_size
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def get_stock(self, part_numbers: Iterable[str]) -> dict[str, StockReading]:
        """Look up stock for many parts using the batch endpoint. Never raises."""
        unique = list(dict.fromkeys(part_numbers))
        results: dict[str, StockReading] = {}
        for i in range(0, len(unique), self.batch_size):
            chunk = unique[i:i + self.batch_size]
            results.update(self._get_batch(chunk))
        return results

    def _get_batch(self, parts: list[str]) -> dict[str, StockReading]:
        try:
            body = self._request_with_retries("/v1/stock", {"part_numbers": ",".join(parts)})
        except StockApiError as e:
            log.warning("stock API unavailable for %s: %s", parts, e)
            return {p: StockReading(p, "unavailable", error=str(e)) for p in parts}

        out: dict[str, StockReading] = {}
        for item in body.get("items", []):
            try:
                pn = item["part_number"]
                out[pn] = StockReading(
                    pn, "ok",
                    warehouses={k: int(v) for k, v in item.get("warehouses", {}).items()},
                    as_of=datetime.fromisoformat(item["as_of"]),
                )
            except (KeyError, TypeError, ValueError) as e:
                log.warning("unreadable stock item %r: %s", item, e)
        for pn in body.get("not_found", []):
            out[pn] = StockReading(pn, "not_found")
        for pn in parts:  # anything the API silently left out
            out.setdefault(pn, StockReading(pn, "unavailable", error="missing from API response"))
        return out

    def _request_with_retries(self, path: str, params: dict) -> dict:
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            retry_after: float | None = None
            try:
                resp = self._http.get(path, params=params)
                if resp.status_code == 200:
                    return resp.json()
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code not in RETRYABLE_STATUS:
                    raise StockApiError(last_error)
                retry_after = _retry_after(resp)
            except httpx.TimeoutException:
                last_error = "timeout"
            except httpx.TransportError as e:
                last_error = f"connection error: {e.__class__.__name__}"
            except ValueError:
                last_error = "invalid JSON"

            if attempt < self.max_retries:
                delay = self._backoff(attempt, retry_after)
                log.info("stock API %s (attempt %d), retrying in %.2fs", last_error, attempt + 1, delay)
                self._sleep(delay)
        raise StockApiError(f"{last_error} after {self.max_retries + 1} attempts")

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        """Exponential backoff with jitter; honours retry_after_seconds, capped at backoff_max_s."""
        delay = self.backoff_base_s * (2 ** attempt)
        delay += random.uniform(0, delay / 2)
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self.backoff_max_s)


class StockApiError(Exception):
    pass


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        value = resp.json().get("retry_after_seconds")
        return float(value) if value is not None else None
    except (ValueError, AttributeError):
        header = resp.headers.get("Retry-After")
        try:
            return float(header) if header else None
        except ValueError:
            return None
