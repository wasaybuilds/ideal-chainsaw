from dataclasses import replace
from datetime import date, timedelta

import pytest

from ridgeline.duplicates import SeenDraft, find_duplicate, line_signature
from ridgeline.models import FlagCode, StepKind
from ridgeline.pricing import price_draft
from ridgeline.routing import resolve_available, route

from conftest import NOW

TODAY = date(2026, 10, 12)

# draft -> (tier, tier approver required, tier approver assigned, specialist review first?)
EXPECTED = {
    "DQ-24101": ("specialist_only", None, None, False),
    "DQ-24102": ("regional_manager", "U01", "U01", False),
    "DQ-24103": ("vp_sales", "U05", "U05", True),          # 22% proposed, 26.22% effective
    "DQ-24104": ("vp_sales", "U05", "U05", True),          # stale stock
    "DQ-24105": ("specialist_only", None, None, True),      # low confidence 0.62
    "DQ-24106": ("regional_manager", "U02", "U04", False),  # $47,652; Tom Becker out -> Grant Holloway
    "DQ-24107": ("regional_manager", "U01", "U01", True),   # 12% proposed, 15.38% effective
    "DQ-24108": ("specialist_only", None, None, True),      # out of stock
    "DQ-24109": ("regional_manager", "U02", "U04", True),   # 18.36%; low confidence + stale stock
}


def step(routing, kind):
    return next((s for s in routing.steps if s.kind == kind), None)


@pytest.mark.parametrize("draft_id", EXPECTED)
def test_sample_routing(repo, drafts, fixture_stock, price_kwargs, rules, approvers, draft_id):
    tier, required, assigned, review_first = EXPECTED[draft_id]
    d = drafts[draft_id]
    r = route(price_draft(d, repo, fixture_stock, **price_kwargs), d.prepared_by, rules, approvers, TODAY)

    assert r.tier == tier
    assert not r.flags
    tier_step = step(r, StepKind.TIER_APPROVAL)
    if required is None:
        assert tier_step is None
    else:
        assert tier_step.required_approver.approver_id == required
        assert tier_step.assigned_approver.approver_id == assigned
        assert bool(tier_step.backup_chain) == (required != assigned)

    # Every quote ends with the preparing specialist's sign-off.
    assert r.steps[-1].kind == StepKind.FINAL_SIGNOFF
    assert r.steps[-1].assigned_approver.approver_id == d.prepared_by
    assert (r.steps[0].kind == StepKind.SPECIALIST_REVIEW) == review_first


def test_low_confidence_needs_review_even_when_specialist_only(repo, drafts, fixture_stock, price_kwargs, rules, approvers):
    d = drafts["DQ-24105"]
    r = route(price_draft(d, repo, fixture_stock, **price_kwargs), d.prepared_by, rules, approvers, TODAY)
    assert r.tier == "specialist_only"
    assert "low_confidence" in r.steps[0].reason


# ---- backups ----

def test_backup_chain_skips_people_who_are_also_out(approvers):
    a = dict(approvers)
    a["U04"] = replace(a["U04"], out_of_office_from=TODAY, out_of_office_to=TODAY)
    who, chain = resolve_available(a["U02"], a, TODAY)
    assert who.approver_id == "U05"
    assert len(chain) == 2


def test_vp_out_has_no_backup(approvers):
    a = dict(approvers)
    a["U05"] = replace(a["U05"], out_of_office_from=TODAY, out_of_office_to=None)
    who, chain = resolve_available(a["U05"], a, TODAY)
    assert who is None and "no backup" in chain[-1]


def test_specialist_backup_loop_detected(approvers):
    a = {k: (replace(v, out_of_office_from=TODAY, out_of_office_to=TODAY) if k.startswith("S") else v)
         for k, v in approvers.items()}
    who, chain = resolve_available(a["S01"], a, TODAY)
    assert who is None and "loop" in chain[-1]


def test_out_of_office_dates_are_inclusive(approvers):
    tom = approvers["U02"]
    assert tom.is_out(date(2026, 10, 12)) and tom.is_out(date(2026, 10, 16))
    assert not tom.is_out(date(2026, 10, 17)) and not tom.is_out(date(2026, 10, 11))


def test_unavailable_approver_is_flagged(repo, drafts, fixture_stock, price_kwargs, rules, approvers):
    a = dict(approvers)
    a["U05"] = replace(a["U05"], out_of_office_from=TODAY, out_of_office_to=TODAY)
    d = drafts["DQ-24104"]
    r = route(price_draft(d, repo, fixture_stock, **price_kwargs), d.prepared_by, rules, a, TODAY)
    assert step(r, StepKind.TIER_APPROVAL).assigned_approver is None
    assert FlagCode.NO_AVAILABLE_APPROVER in {f.code for f in r.flags}


# ---- duplicates ----

def seen(d, duplicate_of=None):
    return SeenDraft(d.draft_id, d.rfq_id, d.created_at, line_signature(d), duplicate_of)


def test_dq24110_duplicates_dq24102(drafts):
    assert find_duplicate(drafts["DQ-24110"], [seen(drafts["DQ-24102"])], timedelta(hours=24)) == "DQ-24102"


def test_not_duplicate_outside_window(drafts):
    old = replace(seen(drafts["DQ-24102"]), created_at=drafts["DQ-24110"].created_at - timedelta(hours=25))
    assert find_duplicate(drafts["DQ-24110"], [old], timedelta(hours=24)) is None


def test_not_duplicate_when_lines_differ(drafts):
    d = drafts["DQ-24110"].model_copy(deep=True)
    d.lines[0].quantity = 4
    assert find_duplicate(d, [seen(drafts["DQ-24102"])], timedelta(hours=24)) is None


def test_same_lines_different_rfq_is_not_duplicate(drafts):
    d = drafts["DQ-24110"].model_copy(update={"rfq_id": "RFQ-9999"})
    assert find_duplicate(d, [seen(drafts["DQ-24102"])], timedelta(hours=24)) is None


def test_line_order_and_confidence_do_not_matter(drafts):
    d = drafts["DQ-24110"].model_copy(deep=True)
    d.lines.reverse()
    d.lines[0].extraction_confidence = 0.5
    assert find_duplicate(d, [seen(drafts["DQ-24102"])], timedelta(hours=24)) == "DQ-24102"


def test_chain_points_at_original(drafts):
    third = drafts["DQ-24110"].model_copy(update={"draft_id": "DQ-X", "created_at": NOW})
    earlier = [seen(drafts["DQ-24102"]), seen(drafts["DQ-24110"], duplicate_of="DQ-24102")]
    assert find_duplicate(third, earlier, timedelta(hours=24)) == "DQ-24102"
