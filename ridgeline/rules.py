"""Load and validate the approval rules YAML."""
from __future__ import annotations

import logging
import threading
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

log = logging.getLogger(__name__)

Metric = Literal["effective_discount_pct", "net_total"]
Op = Literal[">", ">=", "<", "<="]

_OPS = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in the YAML fail loudly


class Condition(_Strict):
    metric: Metric
    op: Op
    value: Decimal

    def matches(self, metrics: dict[str, Decimal | None]) -> bool:
        actual = metrics.get(self.metric)
        return actual is not None and _OPS[self.op](actual, self.value)

    def describe(self) -> str:
        return f"{self.metric} {self.op} {self.value}"


class ApproverSpec(_Strict):
    role: str
    match_customer_region: bool = False


class Tier(_Strict):
    name: str
    approver: ApproverSpec | None = None
    when_any: list[Condition] = []
    default: bool = False


class SpecialistReview(_Strict):
    min_extraction_confidence: float = Field(ge=0, le=1)
    max_stock_age_hours: float = Field(gt=0)
    max_reporting_age_hours: float = Field(gt=0)


class Duplicates(_Strict):
    window_hours: float = Field(gt=0)


class FinalSignoff(_Strict):
    role: str
    assign_to: Literal["preparer"]


class Backups(_Strict):
    follow_backup_chain: bool = True


class Rules(_Strict):
    version: int
    specialist_review: SpecialistReview
    duplicates: Duplicates
    final_signoff: FinalSignoff
    backups: Backups = Backups()
    approval_tiers: list[Tier] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_tiers(self) -> "Rules":
        defaults = [t for t in self.approval_tiers if t.default]
        if len(defaults) != 1 or not self.approval_tiers[-1].default:
            raise ValueError("approval_tiers needs exactly one default tier, and it must be last")
        for t in self.approval_tiers:
            if not t.default and not t.when_any:
                raise ValueError(f"tier {t.name!r} has no conditions and is not the default")
            if t.default and t.when_any:
                raise ValueError(f"default tier {t.name!r} must not have conditions")
        names = [t.name for t in self.approval_tiers]
        if len(names) != len(set(names)):
            raise ValueError("tier names must be unique")
        return self

    def select_tier(self, metrics: dict[str, Decimal | None]) -> tuple[Tier, list[str]]:
        """First tier with a matching condition wins. Returns (tier, matched condition descriptions)."""
        for tier in self.approval_tiers:
            if tier.default:
                return tier, []
            matched = [c.describe() for c in tier.when_any if c.matches(metrics)]
            if matched:
                return tier, matched
        raise AssertionError("unreachable: validator guarantees a default tier")


def load_rules(path: Path) -> Rules:
    with open(path, encoding="utf-8") as f:
        return Rules.model_validate(yaml.safe_load(f))


class RulesProvider:
    """Serves the current rules, reloading the file when it changes on disk.

    A broken edit is logged and ignored, so the last good rules stay in force.
    Raises at startup if the file is invalid from the beginning.
    """

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._rules = load_rules(path)
        self._mtime = path.stat().st_mtime_ns

    def get(self) -> Rules:
        try:
            mtime = self.path.stat().st_mtime_ns
        except OSError:
            return self._rules
        if mtime != self._mtime:
            with self._lock:
                if mtime != self._mtime:
                    try:
                        self._rules = load_rules(self.path)
                        log.info("reloaded approval rules from %s", self.path)
                    except Exception as e:  # keep serving the last good rules
                        log.error("invalid approval rules in %s, keeping previous rules: %s", self.path, e)
                    self._mtime = mtime
        return self._rules
