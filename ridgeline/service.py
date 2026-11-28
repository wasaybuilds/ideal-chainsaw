"""Wires settings, rules, reporting snapshot, stock client and quote store together."""
from __future__ import annotations

import json
from datetime import timedelta

from .config import BUSINESS_TZ, Settings
from .duplicates import SeenDraft, find_duplicate, line_signature
from .models import Draft, DraftStatus, PricedDraft, ProcessedDraft
from .pricing import price_draft
from .reporting import ReportingRepo, build_snapshot
from .routing import route
from .rules import Rules, RulesProvider
from .stock import StockClient
from .store import QuoteStore


class QuoteService:
    def __init__(self, settings: Settings, *, stock_client: StockClient | None = None,
                 rebuild_snapshot: bool = True):
        self.settings = settings
        self.rules = RulesProvider(settings.rules_file)
        if rebuild_snapshot or not settings.snapshot_db.exists():
            build_snapshot(settings.reporting_dir, settings.snapshot_db)
        self.repo = ReportingRepo(settings.snapshot_db)
        self.store = QuoteStore(settings.quotes_db)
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
        self.store.close()
        self.stock.close()

    def load_sample_drafts(self) -> list[Draft]:
        data = json.loads(self.settings.drafts_file.read_text(encoding="utf-8"))
        return [Draft.model_validate(d) for d in data["drafts"]]

    # ---- pricing only ----

    def price(self, drafts: list[Draft], rules: Rules | None = None) -> list[PricedDraft]:
        rules = rules or self.rules.get()
        readings = self.stock.get_stock(l.part_number for d in drafts for l in d.lines)
        now = self.settings.now()
        sr = rules.specialist_review
        return [price_draft(d, self.repo, readings, now=now,
                            stock_max_age=timedelta(hours=sr.max_stock_age_hours),
                            reporting_max_age=timedelta(hours=sr.max_reporting_age_hours),
                            min_confidence=sr.min_extraction_confidence)
                for d in drafts]

    # ---- full processing: duplicates -> pricing -> routing ----

    def _process(self, drafts: list[Draft], dup_of: dict[str, str | None], rules: Rules) -> list[ProcessedDraft]:
        """Price and route every non-duplicate draft (one stock lookup for the whole batch)."""
        to_price = [d for d in drafts if dup_of[d.draft_id] is None]
        priced = {p.draft_id: p for p in self.price(to_price, rules)} if to_price else {}
        approvers = self.repo.get_approvers()
        today = self.settings.now().astimezone(BUSINESS_TZ).date()

        results = []
        for d in drafts:
            if dup_of[d.draft_id]:
                results.append(ProcessedDraft(draft_id=d.draft_id, rfq_id=d.rfq_id,
                                              status=DraftStatus.DUPLICATE, duplicate_of=dup_of[d.draft_id]))
                continue
            p = priced[d.draft_id]
            r = route(p, d.prepared_by, rules, approvers, today)
            status = (DraftStatus.NEEDS_SPECIALIST_REVIEW if p.needs_specialist_review or r.flags
                      else DraftStatus.AWAITING_APPROVAL)
            results.append(ProcessedDraft(draft_id=d.draft_id, rfq_id=d.rfq_id, status=status,
                                          pricing=p, routing=r))
        return results

    def process_batch_dry_run(self, drafts: list[Draft]) -> list[ProcessedDraft]:
        """Process drafts against each other only, in arrival order. Nothing is saved."""
        ordered = sorted(drafts, key=lambda d: d.created_at)
        rules = self.rules.get()
        window = timedelta(hours=rules.duplicates.window_hours)
        seen: list[SeenDraft] = []
        dup_of: dict[str, str | None] = {}
        for d in ordered:
            dup_of[d.draft_id] = find_duplicate(d, seen, window)
            seen.append(SeenDraft(d.draft_id, d.rfq_id, d.created_at, line_signature(d), dup_of[d.draft_id]))
        return self._process(ordered, dup_of, rules)

    def receive(self, draft: Draft) -> ProcessedDraft:
        """Process one incoming draft and record it. Re-sending the same draft_id returns the stored result."""
        rules = self.rules.get()
        window = timedelta(hours=rules.duplicates.window_hours)
        with self.store.lock:
            existing = self.store.get(draft.draft_id)
            if existing is not None:
                return existing
            dup = find_duplicate(draft, self.store.recent_for_rfq(draft.rfq_id, draft.created_at, window), window)
            result = self._process([draft], {draft.draft_id: dup}, rules)[0]
            self.store.save(SeenDraft(draft.draft_id, draft.rfq_id, draft.created_at,
                                      line_signature(draft), result.duplicate_of),
                            result, received_at=self.settings.now())
        return result
