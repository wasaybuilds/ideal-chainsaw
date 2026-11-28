"""End-to-end tests of the HTTP API: access control, approve/reject flow, audit log."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from ridgeline import api
from ridgeline.config import Settings
from ridgeline.service import QuoteService

from conftest import ROOT
from test_service import FakeStock


@pytest.fixture
def client(tmp_path, fixture_stock):
    settings = Settings(snapshot_dir=tmp_path, quotes_db=tmp_path / "quotes.sqlite",
                        rules_file=ROOT / "config" / "approval_rules.yaml")
    svc = QuoteService(settings, stock_client=FakeStock(fixture_stock))
    for d in sorted(svc.load_sample_drafts(), key=lambda d: d.created_at):
        svc.receive(d, "extraction-service")
    api.app.dependency_overrides[api.get_service] = lambda: svc
    c = TestClient(api.app)          # no lifespan: the overridden service is used
    c.svc = svc
    yield c
    api.app.dependency_overrides.clear()
    svc.close()


def as_(user):
    return {"X-User-Id": user}


def actions(client, draft_id):
    return [(a["user_id"], a["action"], a["status_before"], a["status_after"])
            for a in client.get(f"/quotes/{draft_id}", headers=as_("S01")).json()["audit"]]


# ---- identity ----

def test_missing_header_is_401(client):
    assert client.get("/quotes").status_code == 401


def test_unknown_user_is_403(client):
    assert client.get("/quotes", headers=as_("X99")).status_code == 403


# ---- list and view ----

def test_list_and_filters(client):
    all_q = client.get("/quotes", headers=as_("S01")).json()
    assert len(all_q) == 10
    dup = next(q for q in all_q if q["draft_id"] == "DQ-24110")
    assert dup["status"] == "duplicate" and dup["duplicate_of"] == "DQ-24102"

    mine = client.get("/quotes", params={"assigned_to": "me"}, headers=as_("U04")).json()
    assert [q["draft_id"] for q in mine] == ["DQ-24106"]       # DQ-24109 is still in specialist review

    review = client.get("/quotes", params={"status": "needs_specialist_review"}, headers=as_("S01")).json()
    assert len(review) == 6


def test_view_includes_audit_of_intake(client):
    body = client.get("/quotes/DQ-24106", headers=as_("U04")).json()
    assert body["quote"]["routing"]["tier"] == "regional_manager"
    assert body["audit"][0]["action"] == "received"
    assert body["audit"][0]["user_id"] == "extraction-service"
    assert body["audit"][0]["details"]["steps"][0]["backup_chain"]


def test_view_missing_quote_404(client):
    assert client.get("/quotes/NOPE", headers=as_("S01")).status_code == 404


# ---- approve / reject permissions ----

def test_full_flow_manager_tier_with_backup(client):
    # DQ-24106: U02 is out, so U04 approves, then any specialist signs off.
    assert client.post("/quotes/DQ-24106/approve", headers=as_("U02")).status_code == 403   # out of office, not routed to
    assert client.post("/quotes/DQ-24106/approve", headers=as_("S03")).status_code == 403   # specialist can't approve manager step
    assert client.post("/quotes/DQ-24106/approve", headers=as_("U01")).status_code == 403   # wrong region

    r = client.post("/quotes/DQ-24106/approve", headers=as_("U04"), json={"comment": "ok for Tom"})
    assert r.status_code == 200 and r.json()["status"] == "awaiting_final_signoff"

    assert client.post("/quotes/DQ-24106/approve", headers=as_("U04")).status_code == 403   # manager can't sign off
    r = client.post("/quotes/DQ-24106/approve", headers=as_("S03"))
    assert r.status_code == 200 and r.json()["status"] == "approved"

    assert client.post("/quotes/DQ-24106/approve", headers=as_("S03")).status_code == 409   # already approved

    assert actions(client, "DQ-24106") == [
        ("extraction-service", "received", None, "awaiting_approval"),
        ("U02", "approve_refused", "awaiting_approval", "awaiting_approval"),
        ("S03", "approve_refused", "awaiting_approval", "awaiting_approval"),
        ("U01", "approve_refused", "awaiting_approval", "awaiting_approval"),
        ("U04", "approve", "awaiting_approval", "awaiting_final_signoff"),
        ("U04", "approve_refused", "awaiting_final_signoff", "awaiting_final_signoff"),
        ("S03", "approve", "awaiting_final_signoff", "approved"),
        ("S03", "approve_refused", "approved", "approved"),
    ]


def test_specialist_review_then_vp(client):
    # DQ-24103: specialist review -> VP -> final sign-off
    assert client.post("/quotes/DQ-24103/approve", headers=as_("U05")).status_code == 403   # review comes first
    assert client.post("/quotes/DQ-24103/approve", headers=as_("S02")).json()["status"] == "awaiting_approval"
    assert client.post("/quotes/DQ-24103/approve", headers=as_("U05")).json()["status"] == "awaiting_final_signoff"
    q = client.post("/quotes/DQ-24103/approve", headers=as_("S01")).json()
    assert q["status"] == "approved"
    assert [(s["kind"], s["decided_by"]) for s in q["routing"]["steps"]] == [
        ("specialist_review", "S02"), ("tier_approval", "U05"), ("final_signoff", "S01")]


def test_reject_requires_comment_and_cancels_later_steps(client):
    assert client.post("/quotes/DQ-24102/reject", headers=as_("U01"), json={}).status_code == 422
    r = client.post("/quotes/DQ-24102/reject", headers=as_("U01"), json={"comment": "discount too deep"})
    q = r.json()
    assert r.status_code == 200 and q["status"] == "rejected"
    assert [s["status"] for s in q["routing"]["steps"]] == ["rejected", "cancelled"]
    assert client.post("/quotes/DQ-24102/approve", headers=as_("S01")).status_code == 409
    last = client.get("/quotes/DQ-24102", headers=as_("S01")).json()["audit"]
    assert last[1]["details"]["comment"] == "discount too deep"


def test_reject_by_wrong_person_is_403(client):
    assert client.post("/quotes/DQ-24102/reject", headers=as_("U03"), json={"comment": "no"}).status_code == 403


def test_duplicate_cannot_be_approved(client):
    assert client.post("/quotes/DQ-24110/approve", headers=as_("S01")).status_code == 409


def test_edit_is_a_stub(client):
    assert client.patch("/quotes/DQ-24101", headers=as_("S01")).status_code == 501


# ---- intake via HTTP ----

def test_post_draft_resend_returns_200(client):
    draft = next(d for d in client.svc.load_sample_drafts() if d.draft_id == "DQ-24101")
    body = draft.model_dump(mode="json")
    r = client.post("/drafts", json=body, headers=as_("extraction-service"))
    assert r.status_code == 200
    assert client.post("/drafts", json=body, headers=as_("random")).status_code == 403


# ---- audit log is append-only ----

def test_audit_log_cannot_be_changed(client):
    con = sqlite3.connect(client.svc.settings.quotes_db)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE audit_log SET user_id='x'")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM audit_log")
    con.close()
