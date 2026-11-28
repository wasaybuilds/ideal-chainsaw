"""Request and response models."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import AwareDatetime, BaseModel, Field


# ---- Input: drafts as produced by the extraction team ----

class DraftLine(BaseModel):
    line: int
    part_number: str
    description: str
    quantity: int = Field(gt=0)
    unit: str
    extraction_confidence: float


class Draft(BaseModel):
    draft_id: str
    rfq_id: str
    customer_id: str
    created_at: AwareDatetime
    prepared_by: str
    proposed_discount_pct: Decimal = Field(ge=0, lt=100)
    lines: list[DraftLine]
    note: str | None = None


# ---- Flags for the quote specialist ----

class FlagCode(str, Enum):
    # line level
    LOW_CONFIDENCE = "low_confidence"              # rule 8: always flagged, whatever the discount
    EXPIRED_CONTRACT = "expired_contract"          # rule 4: list price used instead
    PART_NOT_IN_CATALOG = "part_not_in_catalog"    # cannot price the line
    PART_DISCONTINUED = "part_discontinued"
    OUT_OF_STOCK = "out_of_stock"                  # rule 9: zero in every warehouse
    NOT_IN_STOCK_API = "not_in_stock_api"          # rule 9: API returned not_found
    STOCK_UNAVAILABLE = "stock_unavailable"        # API failed after retries
    STALE_STOCK = "stale_stock"                    # rule 10: reading older than 24h
    # quote level
    STALE_REPORTING_DATA = "stale_reporting_data"  # rule 10: export older than 36h
    UNKNOWN_CUSTOMER = "unknown_customer"
    NO_AVAILABLE_APPROVER = "no_available_approver"


class Flag(BaseModel):
    code: FlagCode
    message: str


# ---- Output: priced draft ----

class PriceSource(str, Enum):
    CONTRACT = "contract"
    LIST = "list"
    NONE = "none"   # part not in catalog


class StockStatus(str, Enum):
    OK = "ok"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


class LineStock(BaseModel):
    status: StockStatus
    warehouses: dict[str, int] = {}
    total_available: int | None = None
    as_of: datetime | None = None


class PricedLine(BaseModel):
    line: int
    part_number: str
    description: str
    quantity: int
    unit: str
    extraction_confidence: float
    list_price: Decimal | None
    unit_price: Decimal | None
    price_source: PriceSource
    contract_valid_to: str | None = None
    line_list_total: Decimal | None
    line_net_total: Decimal | None
    stock: LineStock
    flags: list[Flag] = []


class PricedDraft(BaseModel):
    draft_id: str
    rfq_id: str
    customer_id: str
    customer_name: str | None
    region: str | None
    proposed_discount_pct: Decimal
    priced_at: datetime
    reporting_exported_at: datetime
    lines: list[PricedLine]
    list_total: Decimal
    net_total: Decimal
    effective_discount: Decimal | None       # exact fraction, for approval thresholds
    effective_discount_pct: Decimal | None   # rounded to 2 dp, for display
    fully_priced: bool
    flags: list[Flag] = []           # quote-level flags
    needs_specialist_review: bool    # any quote or line flag


# ---- Routing ----

class ApproverRef(BaseModel):
    approver_id: str
    name: str
    role: str


class StepKind(str, Enum):
    SPECIALIST_REVIEW = "specialist_review"   # rules 8-10: fix flagged lines before routing
    TIER_APPROVAL = "tier_approval"           # regional manager or VP
    FINAL_SIGNOFF = "final_signoff"           # rule 1: specialist signs off every quote


class StepStatus(str, Enum):
    WAITING = "waiting"       # an earlier step is still open
    PENDING = "pending"       # the current step
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"   # never reached because an earlier step was rejected


class ApprovalStep(BaseModel):
    kind: StepKind
    role: str
    required_approver: ApproverRef | None     # who the rule points at
    assigned_approver: ApproverRef | None     # who actually gets it, after backups
    backup_chain: list[str] = []              # e.g. ["U02 Tom Becker out 2026-10-12..2026-10-16 -> U04"]
    reason: str
    status: StepStatus = StepStatus.WAITING
    decided_by: str | None = None
    decided_at: datetime | None = None
    comment: str | None = None


class Routing(BaseModel):
    tier: str
    matched_conditions: list[str]
    effective_discount_pct: Decimal | None
    net_total: Decimal
    steps: list[ApprovalStep]
    flags: list[Flag] = []


class QuoteStatus(str, Enum):
    DUPLICATE = "duplicate"                               # rule 11: no approval request created
    NEEDS_SPECIALIST_REVIEW = "needs_specialist_review"   # flagged lines must be resolved first
    AWAITING_APPROVAL = "awaiting_approval"               # regional manager / VP
    AWAITING_FINAL_SIGNOFF = "awaiting_final_signoff"     # specialist's final approval
    APPROVED = "approved"
    REJECTED = "rejected"


class Quote(BaseModel):
    draft_id: str
    rfq_id: str
    customer_id: str
    prepared_by: str
    status: QuoteStatus
    duplicate_of: str | None = None
    pricing: PricedDraft | None = None
    routing: Routing | None = None
    version: int = 1                  # bumped on every change, guards against concurrent updates


# ---- API views ----

class QuoteSummary(BaseModel):
    draft_id: str
    rfq_id: str
    customer_id: str
    customer_name: str | None
    status: QuoteStatus
    duplicate_of: str | None
    tier: str | None
    net_total: Decimal | None
    effective_discount_pct: Decimal | None
    current_step: StepKind | None
    current_assignee: str | None      # approver_id the current step is routed to
    updated_at: datetime


class AuditEntry(BaseModel):
    id: int
    at: datetime
    user_id: str
    action: str
    draft_id: str
    status_before: str | None
    status_after: str | None
    details: dict = {}


class QuoteDetail(BaseModel):
    quote: Quote
    audit: list[AuditEntry]


class DecisionRequest(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class RejectRequest(BaseModel):
    comment: str = Field(min_length=1, max_length=2000)   # a rejection must say why
