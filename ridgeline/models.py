"""Request and response models."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field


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
    created_at: datetime
    prepared_by: str
    proposed_discount_pct: Decimal = Field(ge=0, lt=100)
    lines: list[DraftLine]
    note: str | None = None


# ---- Flags for the quote specialist ----

class FlagCode(str, Enum):
    # line level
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
