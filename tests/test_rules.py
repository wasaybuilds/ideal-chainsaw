import os
import time
from decimal import Decimal

import pytest
import yaml
from pydantic import ValidationError

from ridgeline.rules import Rules, RulesProvider

from conftest import ROOT


def raw():
    return yaml.safe_load((ROOT / "config" / "approval_rules.yaml").read_text(encoding="utf-8"))


def pick(rules, discount_pct, net):
    return rules.select_tier({"effective_discount_pct": Decimal(discount_pct), "net_total": Decimal(net)})[0].name


@pytest.mark.parametrize("pct,net,tier", [
    ("15", "24999.99", "specialist_only"),        # 15% or less and under $25k
    ("15.0001", "100", "regional_manager"),       # just over 15%
    ("5", "25000", "regional_manager"),           # $25,000 or more
    ("25", "100", "regional_manager"),            # up to 25%
    ("25.0001", "100", "vp_sales"),
    ("30", "50000", "vp_sales"),                  # highest tier wins
])
def test_boundaries(rules, pct, net, tier):
    assert pick(rules, pct, net) == tier


def test_thresholds_come_from_config():
    data = raw()
    data["approval_tiers"][1]["when_any"][0]["value"] = 10   # regional manager above 10% instead of 15%
    rules = Rules.model_validate(data)
    assert pick(rules, "12", "100") == "regional_manager"


@pytest.mark.parametrize("mutate,err", [
    (lambda d: d["approval_tiers"].pop(), "default"),
    (lambda d: d["approval_tiers"][0]["when_any"][0].update(op="=>"), "op"),
    (lambda d: d["approval_tiers"][0]["when_any"][0].update(metric="discount"), "metric"),
    (lambda d: d["specialist_review"].update(min_extraction_confidnce=0.9), "extra"),
    (lambda d: d["approval_tiers"].insert(0, {"name": "x", "default": True}), "default"),
])
def test_invalid_config_rejected(mutate, err):
    data = raw()
    mutate(data)
    with pytest.raises(ValidationError):
        Rules.model_validate(data)


def test_provider_reloads_on_change_and_keeps_last_good(tmp_path):
    path = tmp_path / "rules.yaml"
    data = raw()
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    provider = RulesProvider(path)
    assert provider.get().specialist_review.min_extraction_confidence == 0.85

    data["specialist_review"]["min_extraction_confidence"] = 0.9
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    os.utime(path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
    assert provider.get().specialist_review.min_extraction_confidence == 0.9

    path.write_text("approval_tiers: [oops", encoding="utf-8")   # broken edit
    os.utime(path, ns=(time.time_ns(), time.time_ns() + 2_000_000))
    assert provider.get().specialist_review.min_extraction_confidence == 0.9
