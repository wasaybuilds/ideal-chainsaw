"""Duplicate draft detection (approval_rules.md rule 11).

A draft is a duplicate when an earlier draft with the same rfq_id and the same
lines arrived within the window. "Same lines" means the same set of
(part_number, quantity, unit), ignoring line numbers, descriptions and
extraction confidence, which can vary between extraction runs.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import Draft


def line_signature(draft: Draft) -> str:
    items = sorted((l.part_number.strip().upper(), l.quantity, l.unit.strip().upper()) for l in draft.lines)
    return "|".join(f"{p}x{q}{u}" for p, q, u in items)


@dataclass(frozen=True)
class SeenDraft:
    draft_id: str
    rfq_id: str
    created_at: datetime
    line_signature: str
    duplicate_of: str | None = None


def find_duplicate(draft: Draft, earlier: list[SeenDraft], window: timedelta) -> str | None:
    """Return the draft_id this draft duplicates, or None.

    Points at the original, not at another duplicate, so a chain of resubmissions
    all name the same first draft.
    """
    sig = line_signature(draft)
    matches = [
        s for s in earlier
        if s.draft_id != draft.draft_id
        and s.rfq_id == draft.rfq_id
        and s.line_signature == sig
        and timedelta(0) <= draft.created_at - s.created_at <= window
    ]
    if not matches:
        return None
    first = min(matches, key=lambda s: s.created_at)
    return first.duplicate_of or first.draft_id
