from datetime import date, timedelta
from decimal import Decimal

import pytest

from ridgeline.models import FlagCode, PriceSource
from ridgeline.pricing import choose_price, price_draft
from ridgeline.reporting import ContractPrice
from ridgeline.stock import StockReading

from conftest import NOW

# (draft, net total, effective discount %) worked out from the data pack by hand
EXPECTED_TOTALS = [
    ("DQ-24101", "435.23", "8.00"),
    ("DQ-24102", "132.46", "18.00"),
    ("DQ-24103", "728.80", "26.22"),
    ("DQ-24104", "2191.00", "30.00"),
    ("DQ-24105", "471.20", "5.00"),
    ("DQ-24106", "47652.00", "5.00"),
    ("DQ-24107", "456.54", "15.38"),
    ("DQ-24108", "1517.40", "10.00"),
    ("DQ-24109", "1409.86", "18.36"),
    ("DQ-24110", "132.46", "18.00"),
]


def codes(item):
    return {f.code for f in item.flags}


@pytest.mark.parametrize("draft_id,net,eff", EXPECTED_TOTALS)
def test_totals_match_hand_calculation(repo, drafts, fixture_stock, price_kwargs, draft_id, net, eff):
    p = price_draft(drafts[draft_id], repo, fixture_stock, **price_kwargs)
    assert p.net_total == Decimal(net)
    assert p.effective_discount_pct == Decimal(eff)
    assert p.fully_priced


def test_contract_price_used_when_valid(repo, drafts, fixture_stock, price_kwargs):
    p = price_draft(drafts["DQ-24103"], repo, fixture_stock, **price_kwargs)
    l1 = p.lines[0]
    assert l1.price_source == PriceSource.CONTRACT
    assert l1.unit_price == Decimal("9.53") and l1.list_price == Decimal("11.21")
    assert p.lines[1].price_source == PriceSource.LIST   # no contract for this part


def test_expired_contract_falls_back_to_list_and_flags(repo, drafts, fixture_stock, price_kwargs):
    p = price_draft(drafts["DQ-24107"], repo, fixture_stock, **price_kwargs)
    l1 = p.lines[0]
    assert l1.price_source == PriceSource.LIST and l1.unit_price == Decimal("8.4")
    assert FlagCode.EXPIRED_CONTRACT in codes(l1)
    assert p.needs_specialist_review


def test_stock_flags_from_fixture(repo, drafts, fixture_stock, price_kwargs):
    p103 = price_draft(drafts["DQ-24103"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.NOT_IN_STOCK_API in codes(p103.lines[2])          # RL120374
    p108 = price_draft(drafts["DQ-24108"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.OUT_OF_STOCK in codes(p108.lines[0])               # RL110322
    p104 = price_draft(drafts["DQ-24104"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.STALE_STOCK in codes(p104.lines[0])                # RL107944, 50h old


def test_low_confidence_lines_flagged(repo, drafts, fixture_stock, price_kwargs):
    p105 = price_draft(drafts["DQ-24105"], repo, fixture_stock, **price_kwargs)
    assert [FlagCode.LOW_CONFIDENCE in codes(l) for l in p105.lines] == [False, False, True]   # 0.62
    p109 = price_draft(drafts["DQ-24109"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.LOW_CONFIDENCE in codes(p109.lines[2])                                     # 0.79
    p103 = price_draft(drafts["DQ-24103"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.LOW_CONFIDENCE not in codes(p103.lines[3])                                 # 0.88 is fine


def test_clean_draft_has_no_flags(repo, drafts, fixture_stock, price_kwargs):
    p = price_draft(drafts["DQ-24101"], repo, fixture_stock, **price_kwargs)
    assert not p.needs_specialist_review


def test_stock_api_down_flags_but_still_prices(repo, drafts, price_kwargs):
    down = {pn: StockReading(pn, "unavailable", error="HTTP 503 after 4 attempts")
            for pn in ("RL104165", "RL134671", "RL159429")}
    p = price_draft(drafts["DQ-24101"], repo, down, **price_kwargs)
    assert p.net_total == Decimal("435.23")
    assert all(FlagCode.STOCK_UNAVAILABLE in codes(l) for l in p.lines)
    assert p.needs_specialist_review


def test_reporting_export_fresh_at_0930_but_stale_after_36h(repo, drafts, fixture_stock, price_kwargs):
    p = price_draft(drafts["DQ-24101"], repo, fixture_stock, **price_kwargs)
    assert FlagCode.STALE_REPORTING_DATA not in codes(p)            # 31.5h old
    later = {**price_kwargs, "now": NOW + timedelta(hours=5)}       # 36.5h old
    p = price_draft(drafts["DQ-24101"], repo, fixture_stock, **later)
    assert FlagCode.STALE_REPORTING_DATA in codes(p)


def test_unknown_part_is_flagged_not_priced(repo, drafts, fixture_stock, price_kwargs):
    d = drafts["DQ-24101"].model_copy(deep=True)
    d.lines[0].part_number = "RL000000"
    p = price_draft(d, repo, fixture_stock, **price_kwargs)
    assert not p.fully_priced
    assert FlagCode.PART_NOT_IN_CATALOG in codes(p.lines[0])
    assert p.lines[0].line_net_total is None


def test_choose_price_edges():
    lp = Decimal("10")
    c = ContractPrice(Decimal("8"), date(2026, 1, 1), date(2026, 10, 12))
    assert choose_price(lp, [c], date(2026, 10, 12))[1] == PriceSource.CONTRACT   # valid_to inclusive
    price, src, _, expired = choose_price(lp, [c], date(2026, 10, 13))
    assert (price, src, expired) == (lp, PriceSource.LIST, c)
    future = ContractPrice(Decimal("7"), date(2026, 11, 1), date(2026, 12, 31))
    price, src, _, expired = choose_price(lp, [future], date(2026, 10, 12))
    assert (price, src, expired) == (lp, PriceSource.LIST, None)                 # future: not expired
