"""FastAPI app.

Run: uvicorn ridgeline.api:app --reload
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from .config import load_settings
from .models import Draft, PricedDraft
from .service import PricingService


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service = PricingService(load_settings())
    yield
    app.state.service.close()


app = FastAPI(title="Ridgeline quote approvals", lifespan=lifespan)


def _service() -> PricingService:
    return app.state.service


@app.post("/drafts/price", response_model=PricedDraft)
def price_one(draft: Draft) -> PricedDraft:
    """Price a single draft and check its stock."""
    return _service().price([draft])[0]


@app.get("/sample-drafts/priced", response_model=list[PricedDraft])
def price_sample_drafts() -> list[PricedDraft]:
    """Price every draft in draft_quotes.json."""
    svc = _service()
    return svc.price(svc.load_sample_drafts())


@app.get("/sample-drafts/{draft_id}/priced", response_model=PricedDraft)
def price_sample_draft(draft_id: str) -> PricedDraft:
    svc = _service()
    draft = next((d for d in svc.load_sample_drafts() if d.draft_id == draft_id), None)
    if draft is None:
        raise HTTPException(404, f"draft {draft_id} not found")
    return svc.price([draft])[0]
