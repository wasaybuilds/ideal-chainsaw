"""Build outputs/routing_results.json (Deliverable 1).

A JSON list with one object per draft, in the order of the input file:

    draft_id                 the draft
    status                   "specialist_only" | "approver_required" | "duplicate"
    net_total                USD, 2 decimals; null for a duplicate
    effective_discount_pct   percentage, 2 decimals (17.5 = 17.5%); null for a duplicate
    approver_id              who approves after the specialist, backup already applied;
                             null when no approver is needed, for a duplicate, or when
                             nobody is available (a specialist flag then says why)
    specialist_review_flags  [{"line": int | null, "reason": str}], [] when none;
                             line is null for flags about the whole quote; [] for a duplicate
    duplicate_of             draft_id of the original draft, else null
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .models import Draft, FlagCode, Quote, StepKind

CENT = Decimal("0.01")

STATUS_SPECIALIST_ONLY = "specialist_only"
STATUS_APPROVER_REQUIRED = "approver_required"
STATUS_DUPLICATE = "duplicate"


def r2(value) -> float | None:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP))


def specialist_review_flags(q: Quote) -> list[dict]:
    p = q.pricing
    flags = [{"line": None, "reason": f.message} for f in p.flags]

    # If the stock API failed for every line, say so once for the whole quote.
    lines_unavailable = [any(f.code == FlagCode.STOCK_UNAVAILABLE for f in l.flags) for l in p.lines]
    whole_quote_stock_down = bool(p.lines) and all(lines_unavailable)
    if whole_quote_stock_down:
        flags.append({"line": None, "reason": "stock unavailable after retries"})

    for l in p.lines:
        for f in l.flags:
            if whole_quote_stock_down and f.code == FlagCode.STOCK_UNAVAILABLE:
                continue
            flags.append({"line": l.line, "reason": f.message})

    if q.routing:
        flags += [{"line": None, "reason": f.message} for f in q.routing.flags]
    return flags


def result_entry(q: Quote) -> dict:
    if q.duplicate_of:
        return {
            "draft_id": q.draft_id,
            "status": STATUS_DUPLICATE,
            "net_total": None,
            "effective_discount_pct": None,
            "approver_id": None,
            "specialist_review_flags": [],
            "duplicate_of": q.duplicate_of,
        }

    tier_step = next((s for s in q.routing.steps if s.kind == StepKind.TIER_APPROVAL), None)
    return {
        "draft_id": q.draft_id,
        "status": STATUS_APPROVER_REQUIRED if tier_step else STATUS_SPECIALIST_ONLY,
        "net_total": r2(q.pricing.net_total),
        "effective_discount_pct": r2(q.pricing.effective_discount_pct),
        "approver_id": tier_step.assigned_approver.approver_id
                       if tier_step and tier_step.assigned_approver else None,
        "specialist_review_flags": specialist_review_flags(q),
        "duplicate_of": None,
    }


def build_results(drafts_in_input_order: list[Draft], quotes: list[Quote]) -> list[dict]:
    by_id = {q.draft_id: q for q in quotes}
    return [result_entry(by_id[d.draft_id]) for d in drafts_in_input_order]
