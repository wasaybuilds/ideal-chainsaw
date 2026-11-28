"""Load the sample drafts into the quotes database, as the extraction service would.

Run: python -m ridgeline.seed
Safe to run twice: drafts already stored are left unchanged.
"""
from __future__ import annotations

from .config import load_settings
from .service import QuoteService


def main() -> None:
    svc = QuoteService(load_settings())
    try:
        drafts = sorted(svc.load_sample_drafts(), key=lambda d: d.created_at)
        for d in drafts:
            quote, created = svc.receive(d, user_id="extraction-service")
            extra = f" duplicate of {quote.duplicate_of}" if quote.duplicate_of else ""
            print(f"{d.draft_id}: {'created' if created else 'already stored'}, {quote.status.value}{extra}")
    finally:
        svc.close()


if __name__ == "__main__":
    main()
