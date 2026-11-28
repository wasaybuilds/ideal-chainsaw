import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ridgeline.models import Draft
from ridgeline.reporting import ReportingRepo, build_snapshot
from ridgeline.stock import StockReading

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime.fromisoformat("2026-10-12T09:30:00-05:00")


@pytest.fixture(scope="session")
def repo(tmp_path_factory):
    db = tmp_path_factory.mktemp("snap") / "reporting.sqlite"
    build_snapshot(ROOT / "reporting_db", db)
    r = ReportingRepo(db)
    yield r
    r.close()


@pytest.fixture(scope="session")
def drafts() -> dict[str, Draft]:
    data = json.loads((ROOT / "draft_quotes.json").read_text(encoding="utf-8"))
    return {d["draft_id"]: Draft.model_validate(d) for d in data["drafts"]}


@pytest.fixture(scope="session")
def fixture_stock(drafts) -> dict[str, StockReading]:
    """What the mock API returns for every draft part with failures turned off."""
    data = json.loads((ROOT / "stock_fixture.json").read_text(encoding="utf-8"))
    out = {}
    for pn in {l.part_number for d in drafts.values() for l in d.lines}:
        v = data.get(pn)
        out[pn] = (StockReading(pn, "ok", warehouses=v["warehouses"], as_of=datetime.fromisoformat(v["as_of"]))
                   if v else StockReading(pn, "not_found"))
    return out


@pytest.fixture
def price_kwargs():
    return dict(now=NOW, stock_max_age=timedelta(hours=24), reporting_max_age=timedelta(hours=36),
                min_confidence=0.85)


@pytest.fixture(scope="session")
def rules():
    from ridgeline.rules import load_rules
    return load_rules(ROOT / "config" / "approval_rules.yaml")


@pytest.fixture(scope="session")
def approvers(repo):
    return repo.get_approvers()
