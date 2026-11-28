import pytest

from ridgeline.config import Settings
from ridgeline.models import DraftStatus
from ridgeline.service import QuoteService

from conftest import ROOT


class FakeStock:
    def __init__(self, readings):
        self.readings = readings
        self.calls = 0

    def get_stock(self, parts):
        self.calls += 1
        return {p: self.readings[p] for p in parts}

    def close(self):
        pass


@pytest.fixture
def service(tmp_path, fixture_stock):
    settings = Settings(snapshot_db=tmp_path / "snap.sqlite", quotes_db=tmp_path / "quotes.sqlite",
                        rules_file=ROOT / "config" / "approval_rules.yaml")
    svc = QuoteService(settings, stock_client=FakeStock(fixture_stock))
    yield svc
    svc.close()


def test_dry_run_over_sample_drafts(service):
    results = {r.draft_id: r for r in service.process_batch_dry_run(service.load_sample_drafts())}
    assert results["DQ-24110"].status == DraftStatus.DUPLICATE
    assert results["DQ-24110"].duplicate_of == "DQ-24102"
    assert results["DQ-24110"].routing is None
    assert {k for k, r in results.items() if r.status == DraftStatus.AWAITING_APPROVAL} == \
        {"DQ-24101", "DQ-24102", "DQ-24106"}
    assert service.stock.calls == 1          # one stock lookup for the whole batch


def test_receive_detects_duplicate_across_calls_and_is_idempotent(service):
    drafts = {d.draft_id: d for d in service.load_sample_drafts()}
    first = service.receive(drafts["DQ-24102"])
    assert first.status == DraftStatus.AWAITING_APPROVAL

    dup = service.receive(drafts["DQ-24110"])
    assert dup.status == DraftStatus.DUPLICATE and dup.duplicate_of == "DQ-24102"

    again = service.receive(drafts["DQ-24102"])   # same draft_id re-sent
    assert again == first
    assert service.store.get("DQ-24110").duplicate_of == "DQ-24102"
