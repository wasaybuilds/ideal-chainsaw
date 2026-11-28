"""Deployment settings, read from RIDGELINE_* environment variables.

Business rules (thresholds, staleness limits, tiers) live in config/approval_rules.yaml.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUSINESS_TZ = ZoneInfo("America/Chicago")

# Policy: process the sample drafts as of Mon Oct 12 2026, 09:30 Central.
SAMPLE_NOW = "2026-10-12T09:30:00-05:00"


@dataclass(frozen=True)
class Settings:
    reporting_dir: Path = PROJECT_ROOT / "reporting_db"
    snapshot_dir: Path = PROJECT_ROOT / "data"   # one reporting_snapshot_<exported_at>.sqlite per export
    quotes_db: Path = PROJECT_ROOT / "data" / "quotes.sqlite"
    rules_file: Path = PROJECT_ROOT / "config" / "approval_rules.yaml"
    drafts_file: Path = PROJECT_ROOT / "draft_quotes.json"

    stock_api_url: str = "http://localhost:8080"
    stock_timeout_s: float = 3.0
    stock_max_retries: int = 3           # retries after the first attempt
    stock_backoff_base_s: float = 0.5    # 0.5s, 1s, 2s ...
    stock_backoff_max_s: float = 4.0
    stock_batch_size: int = 50           # API maximum

    now_override: str | None = SAMPLE_NOW   # None = real clock
    clock: Callable[[], datetime] | None = field(default=None, compare=False)

    def now(self) -> datetime:
        if self.clock is not None:
            return self.clock()
        if self.now_override:
            return datetime.fromisoformat(self.now_override)
        return datetime.now(BUSINESS_TZ)


def load_settings() -> Settings:
    env = lambda name, default: os.environ.get(f"RIDGELINE_{name}", default)
    d = Settings()
    now = env("NOW", SAMPLE_NOW)
    return Settings(
        reporting_dir=Path(env("REPORTING_DIR", d.reporting_dir)),
        snapshot_dir=Path(env("SNAPSHOT_DIR", d.snapshot_dir)),
        quotes_db=Path(env("QUOTES_DB", d.quotes_db)),
        rules_file=Path(env("RULES_FILE", d.rules_file)),
        drafts_file=Path(env("DRAFTS_FILE", d.drafts_file)),
        stock_api_url=env("STOCK_API_URL", d.stock_api_url),
        stock_timeout_s=float(env("STOCK_TIMEOUT_S", d.stock_timeout_s)),
        stock_max_retries=int(env("STOCK_MAX_RETRIES", d.stock_max_retries)),
        stock_backoff_base_s=float(env("STOCK_BACKOFF_BASE_S", d.stock_backoff_base_s)),
        stock_backoff_max_s=float(env("STOCK_BACKOFF_MAX_S", d.stock_backoff_max_s)),
        now_override=None if now.lower() == "live" else now,
    )
