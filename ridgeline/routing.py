"""Decide who approves a priced draft (approval_rules.md rules 1, 6, 7)."""
from __future__ import annotations

from datetime import date

from .models import (ApprovalStep, ApproverRef, Flag, FlagCode, PricedDraft, Routing,
                     StepKind)
from .reporting import Approver
from .rules import ApproverSpec, Rules

HUNDRED = 100


def _ref(a: Approver | None) -> ApproverRef | None:
    return ApproverRef(approver_id=a.approver_id, name=a.name, role=a.role) if a else None


def resolve_available(start: Approver, approvers: dict[str, Approver], today: date,
                      follow_chain: bool = True) -> tuple[Approver | None, list[str]]:
    """Walk backup_approver_id until someone is in the office.

    Returns (approver or None, human-readable chain). Stops on a loop, a missing
    backup, or (if follow_chain is off) after the first backup.
    """
    chain: list[str] = []
    seen: set[str] = set()
    current: Approver | None = start
    while current is not None:
        if not current.is_out(today):
            return current, chain
        seen.add(current.approver_id)
        backup_id = current.backup_approver_id
        away = f"{current.approver_id} {current.name} out {current.out_of_office_from}..{current.out_of_office_to or 'open'}"
        if not backup_id:
            chain.append(f"{away}, no backup set")
            return None, chain
        if backup_id in seen:
            chain.append(f"{away} -> {backup_id} (loop: everyone in the chain is out)")
            return None, chain
        backup = approvers.get(backup_id)
        if backup is None:
            chain.append(f"{away} -> {backup_id} (not in approvers list)")
            return None, chain
        chain.append(f"{away} -> {backup_id} {backup.name}")
        if not follow_chain and backup.is_out(today):
            return None, chain + [f"{backup_id} {backup.name} also out; follow_backup_chain is off"]
        current = backup
    return None, chain


def find_tier_approver(spec: ApproverSpec, region: str | None,
                       approvers: dict[str, Approver]) -> tuple[Approver | None, str | None]:
    """Return (approver, problem). Exactly one person must hold the role (in the region, if required)."""
    candidates = [a for a in approvers.values() if a.role == spec.role]
    if spec.match_customer_region:
        if not region:
            return None, f"customer region unknown, cannot pick a {spec.role}"
        candidates = [a for a in candidates if a.region == region]
    if len(candidates) != 1:
        where = f" for region {region}" if spec.match_customer_region else ""
        return None, f"expected one {spec.role}{where}, found {len(candidates)}"
    return candidates[0], None


def _step(kind: StepKind, role: str, required: Approver | None, approvers: dict[str, Approver],
          today: date, rules: Rules, reason: str, flags: list[Flag]) -> ApprovalStep:
    assigned, chain = (None, [])
    if required is not None:
        assigned, chain = resolve_available(required, approvers, today, rules.backups.follow_backup_chain)
        if assigned is None:
            flags.append(Flag(code=FlagCode.NO_AVAILABLE_APPROVER,
                              message=f"No available {role} for {kind.value}: {'; '.join(chain)}"))
    return ApprovalStep(kind=kind, role=role, required_approver=_ref(required),
                        assigned_approver=_ref(assigned), backup_chain=chain, reason=reason)


def route(priced: PricedDraft, prepared_by: str, rules: Rules,
          approvers: dict[str, Approver], today: date) -> Routing:
    flags: list[Flag] = []
    metrics = {
        "effective_discount_pct": priced.effective_discount * HUNDRED if priced.effective_discount is not None else None,
        "net_total": priced.net_total,
    }
    tier, matched = rules.select_tier(metrics)

    # The specialist who owns the quote: the preparer (rule 1, final_signoff.assign_to).
    specialist_role = rules.final_signoff.role
    specialist = approvers.get(prepared_by)
    if specialist is None or specialist.role != specialist_role:
        flags.append(Flag(code=FlagCode.NO_AVAILABLE_APPROVER,
                          message=f"prepared_by {prepared_by} is not a {specialist_role}; assign a specialist manually."))
        specialist = None

    steps: list[ApprovalStep] = []
    if tier.approver is not None:
        required, problem = find_tier_approver(tier.approver, priced.region, approvers)
        if problem:
            flags.append(Flag(code=FlagCode.NO_AVAILABLE_APPROVER, message=problem))
        steps.append(_step(StepKind.TIER_APPROVAL, tier.approver.role, required, approvers, today,
                           rules, f"tier {tier.name}: {' or '.join(matched)}", flags))

    steps.append(_step(StepKind.FINAL_SIGNOFF, specialist_role, specialist, approvers, today, rules,
                       "a quote specialist signs off every quote"
                       + ("" if tier.approver else f" (tier {tier.name}: no manager approval needed)"),
                       flags))

    # Flagged lines, or a routing problem, put a specialist review in front of everything else.
    flagged = sorted({f.code.value for f in priced.flags} |
                     {f.code.value for l in priced.lines for f in l.flags} |
                     {f.code.value for f in flags})
    if flagged:
        steps.insert(0, _step(StepKind.SPECIALIST_REVIEW, specialist_role, specialist, approvers, today,
                              rules, f"resolve flags before routing: {', '.join(flagged)}", []))

    return Routing(tier=tier.name, matched_conditions=matched,
                   effective_discount_pct=priced.effective_discount_pct,
                   net_total=priced.net_total, steps=steps, flags=flags)
