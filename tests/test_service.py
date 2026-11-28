import pytest

from ridgeline.config import Settings
from ridgeline.models import QuoteStatus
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
    settings = Settings(snapshot_dir=tmp_path, quotes_db=tmp_path / "quotes.sqlite",
                        rules_file=ROOT / "config" / "approval_rules.yaml")
    svc = QuoteService(settings, stock_client=FakeStock(fixture_stock))
    yield svc
    svc.close()


def test_dry_run_over_sample_drafts(service):
    results = {r.draft_id: r for r in service.process_batch_dry_run(service.load_sample_drafts())}
    assert results["DQ-24110"].status == QuoteStatus.DUPLICATE
    assert results["DQ-24110"].duplicate_of == "DQ-24102"
    assert results["DQ-24110"].routing is None
    by_status = {}
    for k, r in results.items():
        by_status.setdefault(r.status, set()).add(k)
    assert by_status[QuoteStatus.AWAITING_FINAL_SIGNOFF] == {"DQ-24101"}
    assert by_status[QuoteStatus.AWAITING_APPROVAL] == {"DQ-24102", "DQ-24106"}
    assert len(by_status[QuoteStatus.NEEDS_SPECIALIST_REVIEW]) == 6
    assert service.stock.calls == 1          # one stock lookup for the whole batch


def test_receive_detects_duplicate_across_calls_and_is_idempotent(service):
    drafts = {d.draft_id: d for d in service.load_sample_drafts()}
    first, created = service.receive(drafts["DQ-24102"], "extraction-service")
    assert created and first.status == QuoteStatus.AWAITING_APPROVAL

    dup, _ = service.receive(drafts["DQ-24110"], "extraction-service")
    assert dup.status == QuoteStatus.DUPLICATE and dup.duplicate_of == "DQ-24102"

    again, created = service.receive(drafts["DQ-24102"], "extraction-service")
    assert not created and again == first
    assert service.store.get("DQ-24110").duplicate_of == "DQ-24102"
