"""Settings, read from environment variables with RIDGELINE_ prefix."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUSINESS_TZ = ZoneInfo("America/Chicago")


def _env(name: str, default: str) -> str:
    return os.environ.get(f"RIDGELINE_{name}", default)


@dataclass(frozen=True)
class Settings:
    reporting_dir: Path = PROJECT_ROOT / "reporting_db"
    snapshot_db: Path = PROJECT_ROOT / "data" / "reporting_snapshot.sqlite"
    drafts_file: Path = PROJECT_ROOT / "draft_quotes.json"

    stock_api_url: str = "http://localhost:8080"
    stock_timeout_s: float = 3.0
    stock_max_retries: int = 3           # retries after the first attempt
    stock_backoff_base_s: float = 0.5    # 0.5s, 1s, 2s ...
    stock_backoff_max_s: float = 4.0
    stock_batch_size: int = 50           # API maximum

    # Policy rule 10: stock reading older than 24h, reporting export older than 36h.
    stock_max_age: timedelta = timedelta(hours=24)
    reporting_max_age: timedelta = timedelta(hours=36)

    # Fixed "now" for the sample drafts (policy: Mon Oct 12 2026, 09:30 Central).
    # Set RIDGELINE_NOW=live to use the real clock.
    now_override: str | None = "2026-10-12T09:30:00-05:00"

    clock: Callable[[], datetime] = field(default=None, compare=False)  # type: ignore[assignment]

    def now(self) -> datetime:
        if self.clock is not None:
            return self.clock()
        if self.now_override:
            return datetime.fromisoformat(self.now_override)
        return datetime.now(BUSINESS_TZ)


def load_settings() -> Settings:
    now = _env("NOW", "2026-10-12T09:30:00-05:00")
    return Settings(
        reporting_dir=Path(_env("REPORTING_DIR", str(PROJECT_ROOT / "reporting_db"))),
        snapshot_db=Path(_env("SNAPSHOT_DB", str(PROJECT_ROOT / "data" / "reporting_snapshot.sqlite"))),
        drafts_file=Path(_env("DRAFTS_FILE", str(PROJECT_ROOT / "draft_quotes.json"))),
        stock_api_url=_env("STOCK_API_URL", "http://localhost:8080"),
        stock_timeout_s=float(_env("STOCK_TIMEOUT_S", "3.0")),
        stock_max_retries=int(_env("STOCK_MAX_RETRIES", "3")),
        stock_backoff_base_s=float(_env("STOCK_BACKOFF_BASE_S", "0.5")),
        stock_backoff_max_s=float(_env("STOCK_BACKOFF_MAX_S", "4.0")),
        stock_max_age=timedelta(hours=float(_env("STOCK_MAX_AGE_HOURS", "24"))),
        reporting_max_age=timedelta(hours=float(_env("REPORTING_MAX_AGE_HOURS", "36"))),
        now_override=None if now.lower() == "live" else now,
    )
