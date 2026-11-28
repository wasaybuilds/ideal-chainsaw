"""Price a draft from the reporting data and attach stock readings.

Pricing rules (approval_rules.md):
  3. Contract price if one is valid today, otherwise list price.
  4. Expired contract -> list price, flag the line.
  5. proposed_discount_pct is applied on top of the line price.
  6. Effective discount = 1 - net total / total at list price.
Stock and freshness checks (rules 9 and 10) add flags; they never block pricing.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .config import BUSINESS_TZ
from .models import (Draft, Flag, FlagCode, LineStock, PricedDraft, PricedLine,
                     PriceSource, StockStatus)
from .reporting import ContractPrice, ReportingRepo
from .stock import StockReading

CENT = Decimal("0.01")
HUNDRED = Decimal(100)


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def choose_price(list_price: Decimal, contracts: list[ContractPrice], today: date
                 ) -> tuple[Decimal, PriceSource, ContractPrice | None, ContractPrice | None]:
    """Return (unit_price, source, contract_used, expired_contract)."""
    valid = [c for c in contracts if c.valid_from <= today <= c.valid_to]
    if valid:
        best = max(valid, key=lambda c: c.valid_from)   # most recent agreement wins
        return best.contract_price, PriceSource.CONTRACT, best, None
    expired = [c for c in contracts if c.valid_to < today]
    latest_expired = max(expired, key=lambda c: c.valid_to) if expired else None
    return list_price, PriceSource.LIST, None, latest_expired


def stock_flags(reading: StockReading | None, now: datetime, max_age: timedelta) -> tuple[LineStock, list[Flag]]:
    if reading is None or reading.status == "unavailable":
        why = reading.error if reading and reading.error else "no response"
        return LineStock(status=StockStatus.UNAVAILABLE), [
            Flag(code=FlagCode.STOCK_UNAVAILABLE, message=f"Stock API could not be reached ({why}); confirm stock manually.")]
    if reading.status == "not_found":
        return LineStock(status=StockStatus.NOT_FOUND), [
            Flag(code=FlagCode.NOT_IN_STOCK_API, message="Part not found in the stock API: backorder, substitute or remove.")]

    stock = LineStock(status=StockStatus.OK, warehouses=reading.warehouses,
                      total_available=reading.total, as_of=reading.as_of)
    flags: list[Flag] = []
    if reading.total <= 0:
        flags.append(Flag(code=FlagCode.OUT_OF_STOCK,
                          message="Out of stock in all warehouses: backorder, substitute or remove."))
    if reading.as_of and now - reading.as_of > max_age:
        hours = (now - reading.as_of).total_seconds() / 3600
        flags.append(Flag(code=FlagCode.STALE_STOCK,
                          message=f"Stock reading is {hours:.0f}h old (as of {reading.as_of.isoformat()}); confirm stock."))
    return stock, flags


def price_draft(draft: Draft, repo: ReportingRepo, stock: dict[str, StockReading], *,
                now: datetime, stock_max_age: timedelta, reporting_max_age: timedelta,
                min_confidence: float) -> PricedDraft:
    today = now.astimezone(BUSINESS_TZ).date()
    discount = draft.proposed_discount_pct / HUNDRED
    quote_flags: list[Flag] = []

    exported_at = repo.exported_at()
    if now - exported_at > reporting_max_age:
        hours = (now - exported_at).total_seconds() / 3600
        quote_flags.append(Flag(code=FlagCode.STALE_REPORTING_DATA,
                                message=f"Reporting export is {hours:.1f}h old (exported {exported_at.isoformat()}); confirm prices."))

    customer = repo.get_customer(draft.customer_id)
    if customer is None:
        quote_flags.append(Flag(code=FlagCode.UNKNOWN_CUSTOMER,
                                message=f"Customer {draft.customer_id} is not in the reporting data; list prices used."))

    lines: list[PricedLine] = []
    list_total = Decimal(0)
    net_total = Decimal(0)
    fully_priced = True

    for dl in draft.lines:
        line_stock, flags = stock_flags(stock.get(dl.part_number), now, stock_max_age)
        if dl.extraction_confidence < min_confidence:
            flags.insert(0, Flag(code=FlagCode.LOW_CONFIDENCE,
                                 message=f"Extraction confidence {dl.extraction_confidence} is below "
                                         f"{min_confidence}; check part, quantity and unit against the RFQ."))
        product = repo.get_product(dl.part_number)

        if product is None:
            fully_priced = False
            flags.insert(0, Flag(code=FlagCode.PART_NOT_IN_CATALOG,
                                 message="Part is not in the product catalog; line cannot be priced."))
            lines.append(PricedLine(**dl.model_dump(), list_price=None, unit_price=None,
                                    price_source=PriceSource.NONE, line_list_total=None,
                                    line_net_total=None, stock=line_stock, flags=flags))
            continue

        contracts = repo.get_contract_prices(draft.customer_id, dl.part_number) if customer else []
        unit_price, source, used, expired = choose_price(product.list_price, contracts, today)
        if expired is not None:
            flags.insert(0, Flag(code=FlagCode.EXPIRED_CONTRACT,
                                 message=f"Contract price {expired.contract_price} expired {expired.valid_to}; list price used."))
        if product.status != "active":
            replacement = f", replaced by {product.replaced_by}" if product.replaced_by else ""
            flags.append(Flag(code=FlagCode.PART_DISCONTINUED,
                              message=f"Part status is {product.status}{replacement}."))

        line_list = money(product.list_price * dl.quantity)
        line_net = money(unit_price * dl.quantity * (1 - discount))
        list_total += line_list
        net_total += line_net

        lines.append(PricedLine(
            **dl.model_dump(), list_price=product.list_price, unit_price=unit_price,
            price_source=source, contract_valid_to=used.valid_to.isoformat() if used else None,
            line_list_total=line_list, line_net_total=line_net, stock=line_stock, flags=flags))

    effective = effective_pct = None
    if list_total > 0:
        effective = 1 - net_total / list_total   # exact; use this for approval thresholds
        effective_pct = (effective * HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)

    return PricedDraft(
        draft_id=draft.draft_id, rfq_id=draft.rfq_id, customer_id=draft.customer_id,
        customer_name=customer.name if customer else None,
        region=customer.region if customer else None,
        proposed_discount_pct=draft.proposed_discount_pct, priced_at=now,
        reporting_exported_at=exported_at, lines=lines,
        list_total=list_total, net_total=net_total,
        effective_discount=effective, effective_discount_pct=effective_pct,
        fully_priced=fully_priced, flags=quote_flags,
        needs_specialist_review=bool(quote_flags) or any(l.flags for l in lines),
    )
