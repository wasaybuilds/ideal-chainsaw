"""FastAPI app.

Run: uvicorn ridgeline.api:app --reload

Every request identifies the caller with an X-User-Id header holding an
approver_id from reporting_db/approvers.csv (e.g. S01, U04). There is no real
authentication yet: this is a stand-in until Ridgeline's SSO is wired in.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status

from .config import load_settings
from .models import (DecisionRequest, Draft, PricedDraft, Quote, QuoteDetail, QuoteStatus,
                     QuoteSummary, RejectRequest)
from .reporting import Approver
from .rules import Rules
from .service import QuoteNotFound, QuoteService
from .store import ConcurrentUpdate
from .workflow import NotAllowed, WorkflowError

# Callers that may submit drafts without being an approver (the extraction team's service).
INTAKE_USERS = {"extraction-service"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service = QuoteService(load_settings())
    yield
    app.state.service.close()


app = FastAPI(title="Ridgeline quote approvals", lifespan=lifespan)


def get_service() -> QuoteService:
    return app.state.service


Service = Annotated[QuoteService, Depends(get_service)]


def _user_id(x_user_id: Annotated[str | None, Header()] = None) -> str:
    if not x_user_id or not x_user_id.strip():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "X-User-Id header is required")
    return x_user_id.strip()


def current_user(svc: Service, user_id: Annotated[str, Depends(_user_id)]) -> Approver:
    user = svc.get_user(user_id)
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"unknown user {user_id}")
    return user


User = Annotated[Approver, Depends(current_user)]


def _not_found(draft_id: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"quote {draft_id} not found")


# ---- Intake ----

@app.post("/drafts", response_model=Quote, status_code=status.HTTP_201_CREATED)
def receive_draft(draft: Draft, svc: Service, response: Response,
                  user_id: Annotated[str, Depends(_user_id)]) -> Quote:
    """Receive a draft: check for duplicates, price it, check stock, route it and save it as a quote."""
    if user_id not in INTAKE_USERS and svc.get_user(user_id) is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"unknown user {user_id}")
    quote, created = svc.receive(draft, user_id)
    if not created:
        response.status_code = status.HTTP_200_OK   # same draft_id sent again
    return quote


# ---- Quotes ----

@app.get("/quotes", response_model=list[QuoteSummary])
def list_quotes(svc: Service, user: User,
                status_: Annotated[QuoteStatus | None, Query(alias="status")] = None,
                assigned_to: Annotated[str | None, Query(description='approver_id, or "me"')] = None,
                ) -> list[QuoteSummary]:
    """List quotes, optionally by status or by who the current step is routed to."""
    if assigned_to == "me":
        assigned_to = user.approver_id
    return svc.list_quotes(status=status_.value if status_ else None, assignee=assigned_to)


@app.get("/quotes/{draft_id}", response_model=QuoteDetail)
def view_quote(draft_id: str, svc: Service, user: User) -> QuoteDetail:
    """One quote with pricing, routing, step decisions and its audit history."""
    try:
        return svc.get_quote(draft_id)
    except QuoteNotFound:
        raise _not_found(draft_id)


def _decide(svc: QuoteService, draft_id: str, user: Approver, approve: bool, comment: str | None) -> Quote:
    try:
        return svc.decide(draft_id, user, approve, comment)
    except QuoteNotFound:
        raise _not_found(draft_id)
    except NotAllowed as e:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(e))
    except (WorkflowError, ConcurrentUpdate) as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))


@app.post("/quotes/{draft_id}/approve", response_model=Quote)
def approve_quote(draft_id: str, svc: Service, user: User, body: DecisionRequest | None = None) -> Quote:
    """Approve the quote's current step. Specialist steps: any quote specialist.
    Manager / VP step: only the approver it was routed to."""
    return _decide(svc, draft_id, user, True, body.comment if body else None)


@app.post("/quotes/{draft_id}/reject", response_model=Quote)
def reject_quote(draft_id: str, body: RejectRequest, svc: Service, user: User) -> Quote:
    """Reject the quote at its current step. Same permissions as approve; a comment is required."""
    return _decide(svc, draft_id, user, False, body.comment)


@app.patch("/quotes/{draft_id}", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def edit_quote(draft_id: str, svc: Service, user: User) -> dict:
    """Edit a quote (not implemented yet).

    A real edit (change a quantity, remove or substitute a line, override a price)
    must not just patch the stored JSON. It has to:
      1. Check permission: only a quote specialist may edit, and only while the
         quote is not approved, rejected or a duplicate.
      2. Re-price the quote from the reporting data and re-check stock, because
         line totals, the effective discount and flags all change. Any manual
         price override needs its own approval (rule 2: never change a price
         without a person approving it).
      3. Re-route it with the current rules: the tier can move (e.g. dropping a
         line can push the effective discount over 15% or 25%), and the
         approver or their backup may be different today.
      4. Reset every approval already given: decisions were made on the old
         numbers, so all steps go back to waiting and the first step to pending.
      5. Write one audit row with the before and after value of every edited
         field (rule 12), plus the old and new tier, approvers and status,
         in the same transaction as the update, guarded by the quote version.
    """
    try:
        svc.get_quote(draft_id)
    except QuoteNotFound:
        raise _not_found(draft_id)
    return {"detail": "Editing quotes is not implemented yet. See the endpoint docstring for what an edit must do."}


# ---- Dry runs and config ----

@app.get("/sample-drafts/processed", response_model=list[Quote])
def process_sample_drafts(svc: Service) -> list[Quote]:
    """Process every draft in draft_quotes.json in arrival order. Nothing is saved."""
    return svc.process_batch_dry_run(svc.load_sample_drafts())


@app.get("/sample-drafts/routing-results")
def sample_routing_results(svc: Service) -> list[dict]:
    """Same document as scripts/process_drafts.py writes to outputs/routing_results.json. Nothing is saved."""
    return svc.routing_results(svc.load_sample_drafts())


@app.post("/drafts/price", response_model=PricedDraft)
def price_one(draft: Draft, svc: Service) -> PricedDraft:
    """Price a single draft and check its stock, without routing or saving it."""
    return svc.price([draft])[0]


@app.get("/rules", response_model=Rules)
def current_rules(svc: Service) -> Rules:
    """The approval rules currently in force (reloaded from YAML when the file changes)."""
    return svc.rules.get()
