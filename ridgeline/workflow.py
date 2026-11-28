"""Approval workflow: who may act on a quote, and what approving or rejecting does.

Steps run in order (specialist_review -> tier_approval -> final_signoff). Only
the first PENDING step can be decided.

Who may decide the current step:
  * specialist_review / final_signoff: any quote specialist (rule 1 says "a quote
    specialist", and the preparer's backups are specialists too).
  * tier_approval: only the approver the quote was routed to (after backups).
    Specialists cannot approve a manager or VP step on their behalf.
"""
from __future__ import annotations

from datetime import datetime

from .models import ApprovalStep, Quote, QuoteStatus, StepKind, StepStatus
from .reporting import Approver

SPECIALIST_STEPS = {StepKind.SPECIALIST_REVIEW, StepKind.FINAL_SIGNOFF}
STATUS_FOR_STEP = {
    StepKind.SPECIALIST_REVIEW: QuoteStatus.NEEDS_SPECIALIST_REVIEW,
    StepKind.TIER_APPROVAL: QuoteStatus.AWAITING_APPROVAL,
    StepKind.FINAL_SIGNOFF: QuoteStatus.AWAITING_FINAL_SIGNOFF,
}
FINAL_STATUSES = {QuoteStatus.APPROVED, QuoteStatus.REJECTED, QuoteStatus.DUPLICATE}


class WorkflowError(Exception):
    """Quote is not in a state where this action makes sense (HTTP 409)."""


class NotAllowed(Exception):
    """User may not decide this step (HTTP 403)."""


def start(steps: list[ApprovalStep]) -> None:
    """Mark the first step pending and the rest waiting."""
    for i, s in enumerate(steps):
        s.status = StepStatus.PENDING if i == 0 else StepStatus.WAITING


def current_step(quote: Quote) -> tuple[int, ApprovalStep] | None:
    if quote.routing is None:
        return None
    return next(((i, s) for i, s in enumerate(quote.routing.steps) if s.status == StepStatus.PENDING), None)


def derive_status(quote: Quote) -> QuoteStatus:
    if quote.duplicate_of:
        return QuoteStatus.DUPLICATE
    steps = quote.routing.steps if quote.routing else []
    if any(s.status == StepStatus.REJECTED for s in steps):
        return QuoteStatus.REJECTED
    cur = current_step(quote)
    if cur is not None:
        return STATUS_FOR_STEP[cur[1].kind]
    return QuoteStatus.APPROVED


def check_can_decide(quote: Quote, user: Approver, specialist_role: str) -> tuple[int, ApprovalStep]:
    if quote.status in FINAL_STATUSES:
        raise WorkflowError(f"quote is {quote.status.value}; nothing to approve or reject")
    cur = current_step(quote)
    if cur is None:
        raise WorkflowError("quote has no pending step")
    i, step = cur
    if step.kind in SPECIALIST_STEPS:
        if user.role != specialist_role:
            raise NotAllowed(f"{step.kind.value} must be decided by a {specialist_role}; "
                             f"{user.approver_id} is a {user.role}")
    else:
        assigned = step.assigned_approver.approver_id if step.assigned_approver else None
        if assigned is None:
            raise NotAllowed(f"{step.kind.value} has no available approver; the quote must be rerouted")
        if user.approver_id != assigned:
            raise NotAllowed(f"{step.kind.value} is routed to {assigned}, not {user.approver_id}")
    return i, step


def decide(quote: Quote, user: Approver, approve: bool, comment: str | None,
           now: datetime, specialist_role: str) -> Quote:
    """Return an updated copy of the quote. Raises NotAllowed or WorkflowError."""
    i, _ = check_can_decide(quote, user, specialist_role)
    q = quote.model_copy(deep=True)
    steps = q.routing.steps
    step = steps[i]
    step.status = StepStatus.APPROVED if approve else StepStatus.REJECTED
    step.decided_by = user.approver_id
    step.decided_at = now
    step.comment = comment
    if approve:
        if i + 1 < len(steps):
            steps[i + 1].status = StepStatus.PENDING
    else:
        for later in steps[i + 1:]:
            later.status = StepStatus.CANCELLED
    q.status = derive_status(q)
    q.version += 1
    return q
