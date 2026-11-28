"""FastAPI app.

Run: uvicorn ridgeline.api:app --reload
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from .config import load_settings
from .models import Draft, PricedDraft, ProcessedDraft
from .rules import Rules
from .service import QuoteService


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service = QuoteService(load_settings())
    yield
    app.state.service.close()


app = FastAPI(title="Ridgeline quote approvals", lifespan=lifespan)


def _service() -> QuoteService:
    return app.state.service


# ---- Drafts: duplicates -> pricing -> routing ----

@app.post("/drafts", response_model=ProcessedDraft)
def receive_draft(draft: Draft) -> ProcessedDraft:
    """Receive a draft: check for duplicates, price it, check stock and route it. Saved for later duplicate checks."""
    return _service().receive(draft)


@app.get("/drafts/{draft_id}", response_model=ProcessedDraft)
def get_draft(draft_id: str) -> ProcessedDraft:
    result = _service().store.get(draft_id)
    if result is None:
        raise HTTPException(404, f"draft {draft_id} not found")
    return result


@app.post("/drafts/price", response_model=PricedDraft)
def price_one(draft: Draft) -> PricedDraft:
    """Price a single draft and check its stock, without routing or saving it."""
    return _service().price([draft])[0]


# ---- Sample data (dry run, nothing saved) ----

@app.get("/sample-drafts/processed", response_model=list[ProcessedDraft])
def process_sample_drafts() -> list[ProcessedDraft]:
    """Process every draft in draft_quotes.json in arrival order. Nothing is saved."""
    svc = _service()
    return svc.process_batch_dry_run(svc.load_sample_drafts())


@app.get("/sample-drafts/priced", response_model=list[PricedDraft])
def price_sample_drafts() -> list[PricedDraft]:
    svc = _service()
    return svc.price(svc.load_sample_drafts())


# ---- Rules ----

@app.get("/rules", response_model=Rules)
def current_rules() -> Rules:
    """The approval rules currently in force (reloaded from YAML when the file changes)."""
    return _service().rules.get()
