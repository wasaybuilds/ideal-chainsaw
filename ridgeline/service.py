"""Wires settings, rules, reporting snapshot, stock client and quote store together."""
from __future__ import annotations

import json
from datetime import timedelta

from .config import BUSINESS_TZ, Settings
from .duplicates import SeenDraft, find_duplicate, line_signature
from .models import Draft, PricedDraft, Quote, QuoteDetail, QuoteStatus, QuoteSummary
from .pricing import price_draft
from .reporting import Approver, ReportingRepo, ensure_snapshot
from .results import build_results
from .routing import route
from .rules import Rules, RulesProvider
from .stock import StockClient
from .store import QuoteStore
from . import workflow


class QuoteNotFound(Exception):
    pass


class QuoteService:
    def __init__(self, settings: Settings, *, stock_client: StockClient | None = None,
                 store: QuoteStore | None = None):
        self.settings = settings
        self.rules = RulesProvider(settings.rules_file)
        self.repo = ReportingRepo(ensure_snapshot(settings.reporting_dir, settings.snapshot_dir))
        self.store = store or QuoteStore(settings.quotes_db)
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

    def get_user(self, user_id: str) -> Approver | None:
        return self.repo.get_approvers().get(user_id)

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

    # ---- intake: duplicates -> pricing -> routing ----

    def _build_quotes(self, drafts: list[Draft], dup_of: dict[str, str | None], rules: Rules) -> list[Quote]:
        """Price and route every non-duplicate draft (one stock lookup for the whole batch)."""
        to_price = [d for d in drafts if dup_of[d.draft_id] is None]
        priced = {p.draft_id: p for p in self.price(to_price, rules)} if to_price else {}
        approvers = self.repo.get_approvers()
        today = self.settings.now().astimezone(BUSINESS_TZ).date()

        quotes = []
        for d in drafts:
            base = dict(draft_id=d.draft_id, rfq_id=d.rfq_id, customer_id=d.customer_id, prepared_by=d.prepared_by)
            if dup_of[d.draft_id]:
                quotes.append(Quote(**base, status=QuoteStatus.DUPLICATE, duplicate_of=dup_of[d.draft_id]))
                continue
            p = priced[d.draft_id]
            r = route(p, d.prepared_by, rules, approvers, today)
            workflow.start(r.steps)
            q = Quote(**base, status=QuoteStatus.NEEDS_SPECIALIST_REVIEW, pricing=p, routing=r)
            q.status = workflow.derive_status(q)
            quotes.append(q)
        return quotes

    def process_batch_dry_run(self, drafts: list[Draft]) -> list[Quote]:
        """Process drafts against each other only, in arrival order. Nothing is saved."""
        ordered = sorted(drafts, key=lambda d: d.created_at)
        rules = self.rules.get()
        window = timedelta(hours=rules.duplicates.window_hours)
        seen: list[SeenDraft] = []
        dup_of: dict[str, str | None] = {}
        for d in ordered:
            dup_of[d.draft_id] = find_duplicate(d, seen, window)
            seen.append(SeenDraft(d.draft_id, d.rfq_id, d.created_at, line_signature(d), dup_of[d.draft_id]))
        return self._build_quotes(ordered, dup_of, rules)

    def routing_results(self, drafts: list[Draft]) -> dict:
        """Dry-run all drafts and build the routing_results.json document, in input order."""
        quotes = self.process_batch_dry_run(drafts)
        return build_results(drafts, quotes, processed_as_of=self.settings.now(),
                             reporting_exported_at=self.repo.exported_at(),
                             rules_file=str(self.settings.rules_file.name))

    def receive(self, draft: Draft, user_id: str) -> tuple[Quote, bool]:
        """Process one incoming draft and save it. Returns (quote, created).

        Re-sending a draft_id that is already stored returns the stored quote unchanged.
        """
        rules = self.rules.get()
        window = timedelta(hours=rules.duplicates.window_hours)
        with self.store.lock:
            existing = self.store.get(draft.draft_id)
            if existing is not None:
                return existing, False
            dup = find_duplicate(draft, self.store.recent_for_rfq(draft.rfq_id, draft.created_at, window), window)
            quote = self._build_quotes([draft], {draft.draft_id: dup}, rules)[0]
            seen = SeenDraft(draft.draft_id, draft.rfq_id, draft.created_at, line_signature(draft), dup)
            details = {"duplicate_of": dup} if dup else {
                "tier": quote.routing.tier,
                "net_total": quote.pricing.net_total,
                "effective_discount_pct": quote.pricing.effective_discount_pct,
                "steps": [{"kind": s.kind.value,
                           "assigned_to": s.assigned_approver.approver_id if s.assigned_approver else None,
                           "backup_chain": s.backup_chain} for s in quote.routing.steps],
            }
            self.store.insert(draft, seen, quote, user_id=user_id, details=details)
        return quote, True

    # ---- quotes ----

    def list_quotes(self, status: str | None = None, assignee: str | None = None) -> list[QuoteSummary]:
        return self.store.list(status=status, assignee=assignee)

    def get_quote(self, draft_id: str) -> QuoteDetail:
        q = self.store.get(draft_id)
        if q is None:
            raise QuoteNotFound(draft_id)
        return QuoteDetail(quote=q, audit=self.store.audit_for(draft_id))

    def decide(self, draft_id: str, user: Approver, approve: bool, comment: str | None) -> Quote:
        """Approve or reject the current step. Refused attempts are audited too."""
        action = "approve" if approve else "reject"
        specialist_role = self.rules.get().final_signoff.role
        with self.store.lock:
            before = self.store.get(draft_id)
            if before is None:
                raise QuoteNotFound(draft_id)
            cur = workflow.current_step(before)
            step_info = {"step": cur[1].kind.value if cur else None, "comment": comment,
                         "user_role": user.role}
            try:
                # Decision time is the real clock (like the audit log), not the pinned policy clock.
                after = workflow.decide(before, user, approve, comment, self.store.wall_clock(), specialist_role)
            except (workflow.NotAllowed, workflow.WorkflowError) as e:
                self.store.record(user_id=user.approver_id, action=f"{action}_refused", draft_id=draft_id,
                                  status=before.status.value, details={**step_info, "reason": str(e)})
                raise
            self.store.update(before, after, user_id=user.approver_id, action=action, details=step_info)
        return after
