"""routing_results.json (Deliverable 1) and the approval-rule tests asked for in Deliverable 2:
one per approval tier, the backup approver, and a duplicate."""
import json
import random
from datetime import timedelta
from decimal import Decimal

import pytest

from ridgeline.results import r2

from conftest import ROOT
from test_service import FakeStock, service  # noqa: F401  (fixture)

KEYS = ["draft_id", "status", "net_total", "effective_discount_pct", "approver_id",
        "specialist_review_flags", "duplicate_of"]

# draft_id -> (status, net_total, effective_discount_pct, approver_id, flagged lines, duplicate_of)
EXPECTED = {
    "DQ-24101": ("specialist_only", 435.23, 8.0, None, [], None),
    "DQ-24102": ("approver_required", 132.46, 18.0, "U01", [], None),
    "DQ-24103": ("approver_required", 728.8, 26.22, "U05", [3], None),
    "DQ-24104": ("approver_required", 2191.0, 30.0, "U05", [1], None),
    "DQ-24105": ("specialist_only", 471.2, 5.0, None, [3], None),
    "DQ-24106": ("approver_required", 47652.0, 5.0, "U04", [], None),
    "DQ-24107": ("approver_required", 456.54, 15.38, "U01", [1], None),
    "DQ-24108": ("specialist_only", 1517.4, 10.0, None, [1], None),
    "DQ-24109": ("approver_required", 1409.86, 18.36, "U04", [3, 6], None),
    "DQ-24110": ("duplicate", None, None, None, [], "DQ-24102"),
}


@pytest.fixture
def results(service):
    return {r["draft_id"]: r for r in service.routing_results(service.load_sample_drafts())}


def one_line_draft(service, discount, qty=1):
    """C1002 (standard pricing, West) buying RL104165 at list price $9.30.

    Boundary tests use qty=10 ($93.00) so the discounted line total is exact to the cent;
    with qty=1, 15% off $9.30 is $7.905, which rounds to $7.91 and reads as 14.95%.
    """
    d = service.load_sample_drafts()[0].model_copy(deep=True)
    d.draft_id, d.rfq_id = "DQ-T", "RFQ-T"
    d.lines = d.lines[:1]
    d.lines[0].quantity = qty
    d.proposed_discount_pct = Decimal(str(discount))
    return d


def route_one(service, draft):
    return service.routing_results([draft])[0]


# ---- Deliverable 2: one test per approval tier, backup, duplicate ----

def test_tier_specialist_only(service, results):
    # Effective discount 15% or less and net under $25,000.
    assert results["DQ-24101"]["status"] == "specialist_only"
    assert results["DQ-24101"]["approver_id"] is None
    r = route_one(service, one_line_draft(service, 15, qty=10))          # exactly 15% stays with the specialist
    assert (r["status"], r["effective_discount_pct"], r["approver_id"]) == ("specialist_only", 15.0, None)


def test_tier_regional_manager_by_discount(service, results):
    # Over 15% up to 25%: regional manager for the customer's region (C1008 is West -> U01).
    assert (results["DQ-24102"]["status"], results["DQ-24102"]["approver_id"]) == ("approver_required", "U01")
    assert route_one(service, one_line_draft(service, 15.01, qty=10))["approver_id"] == "U01"
    assert route_one(service, one_line_draft(service, 25, qty=10))["approver_id"] == "U01"   # 25% is still a manager


def test_tier_regional_manager_by_net_total(service):
    # $25,000 or more at a small discount still needs the regional manager.
    big = one_line_draft(service, 0, qty=2689)        # 2689 x $9.30 = $25,007.70
    r = route_one(service, big)
    assert (r["status"], r["net_total"], r["approver_id"]) == ("approver_required", 25007.7, "U01")
    small = one_line_draft(service, 0, qty=2688)      # $24,998.40
    assert route_one(service, small)["status"] == "specialist_only"


def test_tier_vp(service, results):
    # Over 25%: VP of Sales. DQ-24103 proposes 22% but the contract price takes it to 26.22%.
    assert (results["DQ-24103"]["effective_discount_pct"], results["DQ-24103"]["approver_id"]) == (26.22, "U05")
    assert results["DQ-24104"]["approver_id"] == "U05"
    assert route_one(service, one_line_draft(service, 25.01, qty=10))["approver_id"] == "U05"


def test_backup_approver(service, results):
    # Tom Becker (U02, Central) is out Oct 12-16, so Central quotes go to his backup U04.
    for draft_id in ("DQ-24106", "DQ-24109"):
        assert results[draft_id]["approver_id"] == "U04"
    detail = next(q for q in service.process_batch_dry_run(service.load_sample_drafts())
                  if q.draft_id == "DQ-24106")
    tier = next(s for s in detail.routing.steps if s.kind.value == "tier_approval")
    assert tier.required_approver.approver_id == "U02" and tier.assigned_approver.approver_id == "U04"


def test_duplicate(service, results):
    # Same rfq_id and same lines within 24 hours: no second approval request.
    r = results["DQ-24110"]
    assert r == {"draft_id": "DQ-24110", "status": "duplicate", "net_total": None,
                 "effective_discount_pct": None, "approver_id": None,
                 "specialist_review_flags": [], "duplicate_of": "DQ-24102"}
    assert results["DQ-24102"]["duplicate_of"] is None          # the original is not a duplicate


# ---- Deliverable 1: format ----

def test_every_sample_draft_matches_expected(results):
    for draft_id, (status, net, eff, approver, flagged_lines, dup) in EXPECTED.items():
        r = results[draft_id]
        assert (r["status"], r["net_total"], r["effective_discount_pct"], r["approver_id"], r["duplicate_of"]) \
            == (status, net, eff, approver, dup), draft_id
        assert sorted({f["line"] for f in r["specialist_review_flags"]}) == flagged_lines, draft_id


def test_specialist_review_flag_reasons(results):
    reasons = {(d, f["line"]): f["reason"] for d, r in results.items() for f in r["specialist_review_flags"]}
    assert reasons[("DQ-24105", 3)] == "extraction confidence 0.62"
    assert reasons[("DQ-24109", 3)] == "extraction confidence 0.79"
    assert reasons[("DQ-24104", 1)].startswith("stale stock reading")
    assert reasons[("DQ-24107", 1)].startswith("contract price 6.89 expired")
    assert reasons[("DQ-24108", 1)].startswith("out of stock in all warehouses")
    assert reasons[("DQ-24103", 3)].startswith("part not found in stock API")


def test_stock_down_for_whole_quote_is_one_null_line_flag(service):
    from ridgeline.stock import StockReading
    service.stock.readings = {p: StockReading(p, "unavailable", error="HTTP 503 after 4 attempts")
                              for p in service.stock.readings}
    r = route_one(service, one_line_draft(service, 5))
    assert r["specialist_review_flags"] == [{"line": None, "reason": "stock unavailable after retries"}]
    assert r["net_total"] == 8.84                               # still priced


def test_stale_reporting_data_is_a_quote_level_flag(service):
    service.settings = service.settings.__class__(
        **{**service.settings.__dict__, "now_override": "2026-10-12T15:00:00-05:00"})   # export 37h old
    r = route_one(service, one_line_draft(service, 5))
    assert r["specialist_review_flags"][0]["line"] is None
    assert r["specialist_review_flags"][0]["reason"].startswith("stale pricing data")


def test_order_matches_input_even_when_shuffled(service):
    drafts = service.load_sample_drafts()
    random.Random(7).shuffle(drafts)
    out = service.routing_results(drafts)
    assert [r["draft_id"] for r in out] == [d.draft_id for d in drafts]
    assert next(r for r in out if r["draft_id"] == "DQ-24110")["duplicate_of"] == "DQ-24102"


def test_exact_keys_and_types(results):
    for r in results.values():
        assert list(r) == KEYS
        assert r["status"] in {"specialist_only", "approver_required", "duplicate"}
        assert isinstance(r["specialist_review_flags"], list)
        for f in r["specialist_review_flags"]:
            assert set(f) == {"line", "reason"} and isinstance(f["reason"], str)
            assert f["line"] is None or isinstance(f["line"], int)
        for k in ("net_total", "effective_discount_pct"):
            assert r[k] is None or round(r[k], 2) == r[k]


def test_written_file_matches_spec():
    """outputs/routing_results.json as committed: a list, input order, expected values."""
    path = ROOT / "outputs" / "routing_results.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    order = [d["draft_id"] for d in json.loads((ROOT / "draft_quotes.json").read_text(encoding="utf-8"))["drafts"]]
    assert isinstance(data, list)
    assert [r["draft_id"] for r in data] == order
    for r in data:
        assert list(r) == KEYS
        status, net, eff, approver, flagged_lines, dup = EXPECTED[r["draft_id"]]
        assert (r["status"], r["net_total"], r["effective_discount_pct"], r["approver_id"], r["duplicate_of"]) \
            == (status, net, eff, approver, dup)
        # Stock lines may additionally say "stock unavailable" if the live API failed on that run.
        lines = {f["line"] for f in r["specialist_review_flags"] if "stock unavailable" not in f["reason"]}
        assert sorted(lines) == flagged_lines


def test_r2_rounds_half_up():
    assert r2("0.125") == 0.13 and r2("2.675") == 2.68 and r2(None) is None
