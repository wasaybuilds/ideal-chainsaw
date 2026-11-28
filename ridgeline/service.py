"""Wires settings, reporting snapshot and stock client together."""
from __future__ import annotations

import json

from .config import Settings
from .models import Draft, PricedDraft
from .pricing import price_draft
from .reporting import ReportingRepo, build_snapshot
from .stock import StockClient


class PricingService:
    def __init__(self, settings: Settings, *, stock_client: StockClient | None = None,
                 rebuild_snapshot: bool = True):
        self.settings = settings
        if rebuild_snapshot or not settings.snapshot_db.exists():
            build_snapshot(settings.reporting_dir, settings.snapshot_db)
        self.repo = ReportingRepo(settings.snapshot_db)
        self.stock = stock_client or StockClient(
            settings.stock_api_url,
            timeout_s=settings.stock_timeout_s,
            max_retries=settings.stock_max_retries,
            backoff_base_s=settings.stock_backoff_base_s,
            backoff_max_s=settings.stock_backoff_max_s,
            batch_size=settings.stock_batch_size,
        )

    def close(self) -> None:
        self.repo.close()
        self.stock.close()

    def load_sample_drafts(self) -> list[Draft]:
        data = json.loads(self.settings.drafts_file.read_text(encoding="utf-8"))
        return [Draft.model_validate(d) for d in data["drafts"]]

    def price(self, drafts: list[Draft]) -> list[PricedDraft]:
        # One stock lookup for every part across the batch.
        readings = self.stock.get_stock(l.part_number for d in drafts for l in d.lines)
        now = self.settings.now()
        return [price_draft(d, self.repo, readings, now=now,
                            stock_max_age=self.settings.stock_max_age,
                            reporting_max_age=self.settings.reporting_max_age)
                for d in drafts]
