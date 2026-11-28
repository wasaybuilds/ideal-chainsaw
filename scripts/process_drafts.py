"""Process every draft and write outputs/routing_results.json.

Usage:
    python scripts/process_drafts.py
    python scripts/process_drafts.py --drafts draft_quotes.json --out outputs/routing_results.json

Prices from the reporting snapshot, checks stock through the stock API (start
mock_stock_api.py first, or every line is flagged stock_unavailable), detects
duplicates and routes each draft with config/approval_rules.yaml.

Results keep the order of the input file. Nothing is saved to the quotes database.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ridgeline.config import load_settings  # noqa: E402
from ridgeline.models import Draft  # noqa: E402
from ridgeline.service import QuoteService  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--drafts", type=Path, default=ROOT / "draft_quotes.json")
    ap.add_argument("--out", type=Path, default=ROOT / "outputs" / "routing_results.json")
    args = ap.parse_args()

    settings = replace(load_settings(), drafts_file=args.drafts)
    svc = QuoteService(settings)
    try:
        raw = json.loads(args.drafts.read_text(encoding="utf-8"))
        drafts = [Draft.model_validate(d) for d in raw["drafts"]]
        ids = [d.draft_id for d in drafts]
        if len(ids) != len(set(ids)):
            print("error: draft_id values are not unique in the input file", file=sys.stderr)
            return 2
        doc = svc.routing_results(drafts)
    finally:
        svc.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(args.out)

    print(f"wrote {len(doc['results'])} results to {args.out}")
    for r in doc["results"]:
        if r["is_duplicate"]:
            print(f"  {r['draft_id']}  duplicate of {r['duplicate_of']}")
            continue
        who = r["tier_approver_assigned"] or "-"
        if r["backup_used"]:
            who += f" (for {r['tier_approver_required']})"
        flags = sorted({f["code"] for f in r["flags"]})
        print(f"  {r['draft_id']}  {r['effective_discount_pct']:>6.2f}%  ${r['net_total']:>10,.2f}  "
              f"{r['approval_tier']:<17} {who:<14} {', '.join(flags) or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
