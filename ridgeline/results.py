"""Build routing_results.json: one entry per draft, in the input order.

Conventions:
  * money and percentages are JSON numbers rounded to 2 decimals (half up)
  * null means "does not apply" (e.g. pricing on a duplicate, tier approver on a
    specialist-only quote, unit price on a part that is not in the catalog)
"""
from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from .models import Draft, Quote, StepKind

CENT = Decimal("0.01")


def r2(value) -> float | None:
    if value is None:
        return None
    return float(Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP))


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _step(q: Quote, kind: StepKind):
    if q.routing is None:
        return None
    return next((s for s in q.routing.steps if s.kind == kind), None)


def _approver_id(ref) -> str | None:
    return ref.approver_id if ref else None


def result_entry(draft: Draft, q: Quote) -> dict:
    p, r = q.pricing, q.routing
    tier_step = _step(q, StepKind.TIER_APPROVAL)
    signoff = _step(q, StepKind.FINAL_SIGNOFF)

    flags = None
    if p is not None:
        flags = [{"line": None, "part_number": None, "code": f.code.value, "message": f.message} for f in p.flags]
        flags += [{"line": l.line, "part_number": l.part_number, "code": f.code.value, "message": f.message}
                  for l in p.lines for f in l.flags]
        flags += [{"line": None, "part_number": None, "code": f.code.value, "message": f.message}
                  for f in (r.flags if r else [])]

    return {
        "draft_id": draft.draft_id,
        "rfq_id": draft.rfq_id,
        "customer_id": draft.customer_id,
        "customer_name": p.customer_name if p else None,
        "region": p.region if p else None,
        "prepared_by": draft.prepared_by,
        "created_at": draft.created_at.isoformat(),
        "status": q.status.value,
        "is_duplicate": q.duplicate_of is not None,
        "duplicate_of": q.duplicate_of,

        "proposed_discount_pct": r2(draft.proposed_discount_pct),
        "list_total": r2(p.list_total) if p else None,
        "net_total": r2(p.net_total) if p else None,
        "effective_discount_pct": r2(p.effective_discount_pct) if p else None,
        "fully_priced": p.fully_priced if p else None,

        "approval_tier": r.tier if r else None,
        "tier_reason": " or ".join(r.matched_conditions) if r and r.matched_conditions else None,
        "tier_approver_role": tier_step.role if tier_step else None,
        "tier_approver_required": _approver_id(tier_step.required_approver) if tier_step else None,
        "tier_approver_assigned": _approver_id(tier_step.assigned_approver) if tier_step else None,
        "backup_used": bool(tier_step.backup_chain) if tier_step else None,
        "backup_chain": (tier_step.backup_chain or None) if tier_step else None,
        "final_signoff_specialist": _approver_id(signoff.assigned_approver) if signoff else None,

        "needs_specialist_review": (p.needs_specialist_review or bool(r and r.flags)) if p else None,
        "approval_steps": [
            {"step": s.kind.value, "role": s.role,
             "required_approver": _approver_id(s.required_approver),
             "assigned_approver": _approver_id(s.assigned_approver),
             "reason": s.reason}
            for s in r.steps
        ] if r else None,
        "flags": flags,

        "lines": [
            {
                "line": l.line,
                "part_number": l.part_number,
                "quantity": l.quantity,
                "unit": l.unit,
                "extraction_confidence": r2(l.extraction_confidence),
                "price_source": l.price_source.value if l.price_source.value != "none" else None,
                "list_price": r2(l.list_price),
                "unit_price": r2(l.unit_price),
                "contract_valid_to": l.contract_valid_to,
                "line_list_total": r2(l.line_list_total),
                "line_net_total": r2(l.line_net_total),
                "stock_status": l.stock.status.value,
                "stock_total_available": l.stock.total_available,
                "stock_by_warehouse": l.stock.warehouses or None,
                "stock_as_of": _iso(l.stock.as_of),
                "flags": [f.code.value for f in l.flags] or None,
            }
            for l in p.lines
        ] if p else None,
    }


def build_results(drafts_in_input_order: list[Draft], quotes: list[Quote], *, processed_as_of: datetime,
                  reporting_exported_at: datetime, rules_file: str) -> dict:
    by_id = {q.draft_id: q for q in quotes}
    return {
        "processed_as_of": processed_as_of.isoformat(),
        "reporting_exported_at": reporting_exported_at.isoformat(),
        "rules_file": rules_file,
        "draft_count": len(drafts_in_input_order),
        "results": [result_entry(d, by_id[d.draft_id]) for d in drafts_in_input_order],
    }
