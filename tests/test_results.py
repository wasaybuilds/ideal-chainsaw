import json
import random

from ridgeline.results import r2

from test_service import FakeStock, service  # noqa: F401  (fixture)


def doc_for(service, drafts=None):
    return service.routing_results(drafts or service.load_sample_drafts())


def test_order_matches_input_even_when_shuffled(service):
    drafts = service.load_sample_drafts()
    random.Random(7).shuffle(drafts)
    doc = doc_for(service, drafts)
    assert [r["draft_id"] for r in doc["results"]] == [d.draft_id for d in drafts]
    # duplicate detection still uses arrival time, not file order
    dup = next(r for r in doc["results"] if r["draft_id"] == "DQ-24110")
    assert dup["duplicate_of"] == "DQ-24102"


def test_sample_values(service):
    res = {r["draft_id"]: r for r in doc_for(service)["results"]}
    r = res["DQ-24106"]
    assert (r["net_total"], r["effective_discount_pct"], r["approval_tier"]) == (47652.0, 5.0, "regional_manager")
    assert (r["tier_approver_required"], r["tier_approver_assigned"], r["backup_used"]) == ("U02", "U04", True)
    assert r["tier_reason"] == "net_total >= 25000"

    r = res["DQ-24103"]
    assert r["effective_discount_pct"] == 26.22 and r["approval_tier"] == "vp_sales"
    assert {"line": 3, "part_number": "RL120374", "code": "not_in_stock_api"} in \
        [{k: f[k] for k in ("line", "part_number", "code")} for f in r["flags"]]


def test_nulls_where_not_applicable(service):
    res = {r["draft_id"]: r for r in doc_for(service)["results"]}
    dup = res["DQ-24110"]
    for key in ("net_total", "list_total", "effective_discount_pct", "approval_tier", "lines", "flags",
                "approval_steps", "tier_approver_assigned", "needs_specialist_review", "customer_name"):
        assert dup[key] is None, key
    assert dup["is_duplicate"] is True

    solo = res["DQ-24101"]                                   # specialist only
    assert solo["tier_approver_role"] is None and solo["backup_used"] is None and solo["tier_reason"] is None
    assert solo["final_signoff_specialist"] == "S01"
    assert solo["flags"] == [] and solo["lines"][0]["flags"] is None

    no_backup = res["DQ-24102"]
    assert no_backup["backup_used"] is False and no_backup["backup_chain"] is None

    list_line = res["DQ-24101"]["lines"][0]
    assert list_line["price_source"] == "list" and list_line["contract_valid_to"] is None

    missing = res["DQ-24103"]["lines"][2]                     # not in stock API
    assert missing["stock_total_available"] is None and missing["stock_as_of"] is None


def test_unknown_part_has_null_prices(service):
    d = service.load_sample_drafts()[0].model_copy(deep=True)
    d.lines[0].part_number = "RL000000"
    service.stock.readings = {**service.stock.readings, "RL000000": service.stock.readings["RL120374"]}
    line = doc_for(service, [d])["results"][0]["lines"][0]
    assert line["price_source"] is None and line["unit_price"] is None and line["line_net_total"] is None
    assert "part_not_in_catalog" in line["flags"]


def test_numbers_have_at_most_two_decimals(service):
    text = json.dumps(doc_for(service))
    doc = json.loads(text)

    def walk(v):
        if isinstance(v, float):
            assert round(v, 2) == v, v
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(doc)


def test_r2_rounds_half_up():
    assert r2("0.125") == 0.13 and r2("2.675") == 2.68 and r2(None) is None
