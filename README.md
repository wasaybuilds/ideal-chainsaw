# Ridgeline Quote Approvals

A service that takes Ridgeline's draft quotes and gets each one ready for approval. It prices every line from the reporting database, checks stock through the stock API, flags anything a quote specialist needs to look at, detects duplicate drafts, and routes each quote to the right approver under Ridgeline's approval policy. Approvers act through a small HTTP API, and every action is recorded in an audit log.

The service only ever reads from SAP data. It never writes to SAP or to the reporting database. All data in this repository is fictional.

## Repository

**GitHub:** https://github.com/wasaybuilds/ideal-chainsaw

```
config/approval_rules.yaml   Approval policy as configuration (thresholds, tiers, limits)
ridgeline/
  api.py                     FastAPI app: quotes, approve/reject, intake, dry runs
  service.py                 Ties pricing, stock, routing, workflow and storage together
  pricing.py                 Contract/list price selection, discount, effective discount, line flags
  stock.py                   Stock API client: timeout, retries with backoff, never blocks a quote
  routing.py                 Picks the approval tier and approver, follows backups
  duplicates.py              Duplicate draft detection
  workflow.py                Who may approve or reject which step
  rules.py                   Loads and validates the YAML rules, reloads them when the file changes
  reporting.py               Read-only snapshot of the reporting export (SQLite)
  store.py                   Quotes and append-only audit log (SQLite)
  results.py                 Builds routing_results.json
  seed.py                    Loads the sample drafts into the quotes database
scripts/process_drafts.py    Processes all drafts and writes outputs/routing_results.json
outputs/routing_results.json Result for the 10 sample drafts
tests/                       pytest suite (90 tests)
```

Input data provided by Ridgeline:

| File | What it is |
|---|---|
| `draft_quotes.json` | 10 draft quotes produced by the extraction team |
| `approval_rules.md` | Ridgeline's approval policy (implemented in `config/approval_rules.yaml`) |
| `reporting_db/` | Read-only nightly export from SAP: `products.csv`, `customers.csv`, `contract_prices.csv`, `approvers.csv`, `export_metadata.json` |
| `stock_api.md` | Stock API spec |
| `mock_stock_api.py`, `stock_fixture.json` | Local mock of the stock API (Python standard library only) |

## How to Run

Requires Python 3.11 or later (developed and tested on 3.13).

```bash
python -m venv .venv
.venv/Scripts/activate          # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Settings are read from `RIDGELINE_*` environment variables; every one has a working default. See `.env.example` for the full list (copy it to `.env` only if you need to override something).

Start the mock stock API (port 8080; 10% of requests fail on purpose, set `MOCK_FAILURE_RATE=0` to turn that off):

```bash
python mock_stock_api.py
```

**Write `outputs/routing_results.json`** for every draft, in the same order as `draft_quotes.json`:

```bash
python scripts/process_drafts.py
python scripts/process_drafts.py --drafts other_drafts.json --out outputs/other.json
```

The file is a JSON list with one object per draft:

```json
{
  "draft_id": "DQ-24109",
  "status": "approver_required",
  "net_total": 1409.86,
  "effective_discount_pct": 18.36,
  "approver_id": "U04",
  "specialist_review_flags": [
    {"line": 3, "reason": "extraction confidence 0.79"},
    {"line": 6, "reason": "stale stock reading, 50h old (as of 2026-10-10T08:00:00-05:00)"}
  ],
  "duplicate_of": null
}
```

- `status` is `specialist_only`, `approver_required` or `duplicate`.
- `net_total` and `effective_discount_pct` are rounded to 2 decimals.
- `approver_id` already has any backup applied.
- `specialist_review_flags` is `[]` when there are none. A flag with `"line": null` applies to the whole quote, such as stale reporting data, or the stock API failing for every line.
- Values that don't apply are `null`: pricing and approver on a duplicate, and the approver on a `specialist_only` quote.

The script doesn't save anything to the quotes database.

**Run the API** and open the interactive docs at http://localhost:8000/docs:

```bash
python -m uvicorn ridgeline.api:app --port 8000
python -m ridgeline.seed        # load the sample drafts as quotes (safe to run twice)
```

Every request needs an `X-User-Id` header containing an `approver_id` from `reporting_db/approvers.csv` (for example `S01`, `U01`, `U04`, `U05`). The extraction service submits drafts as `extraction-service`.

| Endpoint | Purpose |
|---|---|
| `GET /quotes?status=&assigned_to=me` | List quotes, optionally filtered by status or by who the current step is routed to |
| `GET /quotes/{id}` | One quote with pricing, routing, step decisions and its audit history |
| `POST /quotes/{id}/approve` | Approve the current step (optional `comment`) |
| `POST /quotes/{id}/reject` | Reject at the current step (`comment` required) |
| `PATCH /quotes/{id}` | Edit stub, returns 501; its docstring describes what a real edit must do |
| `POST /drafts` | Submit a new draft (duplicate check, pricing, routing, saved as a quote) |
| `GET /sample-drafts/routing-results` | The same document the script writes |
| `GET /rules` | The approval rules currently in force |

**Run the tests:**

```bash
python -m pytest
```

To run only the approval-rule tests (one per tier, the backup approver and the duplicate):

```bash
python -m pytest tests/test_results.py -k "tier or backup or duplicate" -v
```

| Test | Covers |
|---|---|
| `test_tier_specialist_only` | Effective discount 15% or less and net under $25,000, including exactly 15% |
| `test_tier_regional_manager_by_discount` | Over 15% up to 25%, routed to the customer's regional manager, including exactly 25% |
| `test_tier_regional_manager_by_net_total` | Net total $25,000 or more at a low discount, and $24,998.40 staying with the specialist |
| `test_tier_vp` | Over 25%, including DQ-24103, where the contract price lifts 22% proposed to 26.22% effective |
| `test_backup_approver` | U02 is out, so DQ-24106 and DQ-24109 go to backup U04 |
| `test_duplicate` | DQ-24110 is reported as a duplicate of DQ-24102 with no approver |

The rest of the suite covers pricing, stock retries, backup chains and loops, rule validation, permissions, the audit log, and the format of `outputs/routing_results.json` (including the committed file itself).

**Settings** (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `RIDGELINE_NOW` | `2026-10-12T09:30:00-05:00` | The "current time" used by the policy. Set to `live` to use the real clock |
| `RIDGELINE_STOCK_API_URL` | `http://localhost:8080` | Stock API base URL |
| `RIDGELINE_STOCK_TIMEOUT_S` / `_MAX_RETRIES` | `3.0` / `3` | Stock API timeout and retries |
| `RIDGELINE_QUOTES_DB` | `data/quotes.sqlite` | The service's own database |
| `RIDGELINE_RULES_FILE` | `config/approval_rules.yaml` | Approval rules |

## Approach

Each draft goes through the same pipeline:

1. **Duplicate check.** A draft with the same `rfq_id` and the same lines (part, quantity and unit, in any order) as a draft received in the previous 24 hours is marked as a duplicate of the original, and no approval request is created. DQ-24110 duplicates DQ-24102.
2. **Pricing.** The customer's contract price is used when one is valid today; otherwise the list price. An expired contract falls back to list price and flags the line. The proposed discount is applied on top. Money is handled with `Decimal` and rounded to the cent per line.
3. **Stock.** All parts are looked up in one batch call. Lines that are out of stock everywhere, missing from the stock API, have a stock reading older than 24 hours, or couldn't be checked are flagged.
4. **Specialist flags.** Lines with extraction confidence below 0.85 are always flagged, whatever the discount. So is a reporting export older than 36 hours.
5. **Routing.** The effective discount is `1 - net total / total at list price`. Tiers are checked in order, and the first match wins:

   | Condition | Approver |
   |---|---|
   | Effective discount over 25% | VP of Sales |
   | Effective discount over 15%, or net total $25,000 or more | Regional manager for the customer's region |
   | Otherwise | Quote specialist only |

   If the approver is out of office, the quote goes to their backup, following the chain while backups are also out. Loops and missing backups are detected and flagged instead of leaving the quote with nobody.
6. **Workflow.** A quote's steps are: specialist review (only if anything was flagged), then the tier approval (if any), then the specialist's final sign-off. Specialist steps can be decided by any quote specialist. The manager or VP step can only be decided by the person it was routed to. Anyone else gets a 403.

The thresholds, roles, confidence cutoff, staleness limits and duplicate window all live in `config/approval_rules.yaml`. Ridgeline can change them without a code change. The service picks up edits automatically and rejects an invalid file, keeping the last good rules in force.

Results for the sample drafts (as of Monday Oct 12, 2026, 09:30 Central):

| Draft | Effective discount | Net total | Tier | Routed to | Specialist flags |
|---|---|---|---|---|---|
| DQ-24101 | 8.00% | $435.23 | Specialist only | — | — |
| DQ-24102 | 18.00% | $132.46 | Regional manager | U01 | — |
| DQ-24103 | 26.22% | $728.80 | VP | U05 | Part not in stock API |
| DQ-24104 | 30.00% | $2,191.00 | VP | U05 | Stale stock reading |
| DQ-24105 | 5.00% | $471.20 | Specialist only | — | Low confidence (0.62) |
| DQ-24106 | 5.00% | $47,652.00 | Regional manager | U04, backup for U02 | — |
| DQ-24107 | 15.38% | $456.54 | Regional manager | U01 | Expired contract |
| DQ-24108 | 10.00% | $1,517.40 | Specialist only | — | Out of stock |
| DQ-24109 | 18.36% | $1,409.86 | Regional manager | U04, backup for U02 | Low confidence (0.79), stale stock |
| DQ-24110 | — | — | — | — | Duplicate of DQ-24102 |

Because the discount stacks on top of contract prices, the effective discount can be higher than the proposed one: DQ-24103 proposes 22% but comes out at 26.22%, and DQ-24107 proposes 12% but comes out at 15.38%.

## Reliability

- **The stock API never blocks a quote.** Each call has a 3-second timeout and up to 3 retries with exponential backoff and jitter, honouring the API's `retry_after_seconds`. If it still fails, the quote is priced and routed anyway, and the affected lines are flagged `stock_unavailable` for the specialist.
- **Stale data is flagged, not trusted.** Stock readings older than 24 hours and reporting exports older than 36 hours are flagged for the specialist.
- **SAP and the reporting data are read-only.** The CSV export is copied into a SQLite snapshot that the service opens in read-only mode. Each export gets its own snapshot file, so running processes never fight over one file.
- **The audit log can't miss a change.** Each change to a quote and its audit row are written in one transaction. The audit table is append-only (database triggers block updates and deletes), and refused approval attempts are recorded too.
- **Concurrent approvals are safe.** Each quote has a version number; if two people act on the same quote at once, the second gets a 409 instead of overwriting the first.
- **Intake is idempotent.** Re-sending a draft with the same `draft_id` returns the stored quote instead of creating a second one.
- **Exact thresholds.** Routing compares the exact effective discount, not the rounded one, so a quote at 15.004% still goes to a regional manager.
- **Tests.** 90 tests cover the expected totals and routing for every sample draft, tier boundaries, backups and loops, duplicates, stock retries and failures, permissions, the audit log, rule validation, and the output file format.

## Production

```mermaid
flowchart LR
    subgraph RL["Ridgeline network"]
        SAP[("SAP ERP<br/>system of record")]
        RDB[("Reporting DB<br/>nightly export")]
        STOCK["Stock API<br/>hourly, read-only"]
        SSO["SSO / directory"]
    end
    EXT["Extraction service<br/>RFQ to draft quote"] -->|POST /drafts| SVC
    SAP -. "nightly export (Ridgeline IT)" .-> RDB
    RDB -->|"read-only user, snapshot per export"| SVC
    STOCK -->|"GET only, timeout + retries"| SVC
    SSO -->|"user + role"| SVC
    SVC["Quote Approval Service<br/>container, 2+ instances"] <--> PG[("Postgres<br/>quotes + append-only audit log")]
    RULES[("Approval rules<br/>versioned config")] --> SVC
    SVC -->|"quote reached you"| NOTIFY["Teams / email<br/>to approver"]
    APPROVER["Specialist / manager / VP"] -->|"approve / reject"| SVC
    SVC -->|"approved quote PDF"| SALES["Sales rep sends<br/>to customer"]
    SVC --> MON["Metrics, logs, alerts"]
    SVC -.-x|"never writes"| SAP
```

**How it is deployed and connects without writing to SAP**

- Runs as a container (two or more instances behind a load balancer) inside Ridgeline's network, next to the reporting replica and the stock API.
- Reads the reporting DB with a read-only database user and keeps a read-only snapshot per export. Calls the stock API with GET only.
- Holds **no SAP credentials at all**, so it cannot write to SAP even by mistake. Its own state (quotes, approvals, audit log) lives in its own Postgres database.
- An approved quote leaves as a PDF or email the sales rep sends. If SAP write access is approved later, a separate adapter can create the SAP quote from the approved record and its audit trail.

**What to monitor**

- **Time from draft to approval** (p50 and p90, by tier and by approver). This is the number the project exists to improve: 4 to 6 hours today for quotes over 15%.
- Quotes waiting per approver and the age of the oldest one, with an alert when a quote waits more than 2 hours (escalate to the backup).
- Stock API error rate, retries per call, and how many quotes were flagged "stock unavailable".
- Age of the reporting export, with an alert past 36 hours (the Oct 12 export never arrived in the sample data).
- Share of quotes with specialist flags, by reason, as a signal of extraction quality; rule reloads and rejected rule files.

**Changing approval rules without a code release**

- Thresholds, tiers, staleness limits and the duplicate window already live in `config/approval_rules.yaml`, are validated strictly, and are reloaded when the file changes (a bad edit keeps the last good rules).
- In production the rules move to a versioned table edited through a small admin screen, with a second person approving each change.
- Each quote records the rule version it was routed under, and every rule change goes into the audit log.
- Approvers, regions, backups and out-of-office dates come from the reporting DB or HR directory, so they change without a deploy.

**With two more weeks**

In priority order, these are what I'd build before go-live:

- **Authentication.** `X-User-Id` is a stand-in. Replace it with Ridgeline's single sign-on, and map users to approvers from a maintained directory rather than the nightly CSV.
- **Editing quotes.** `PATCH /quotes/{id}` is a stub. A real edit must re-price the quote, re-check stock, re-route it under the current rules, reset every approval already given, and audit the before and after value of each changed field. Any manual price change needs its own approval (policy rule 2).
- **Re-routing.** A quote whose approver is unavailable (for example, the VP is out with no backup) currently waits for a specialist. It needs a way to re-route once someone is back, or an escalation path.
- **Database.** Move from SQLite to Postgres for multiple service instances, and back up the audit log.
- **Reporting refresh.** Build the snapshot on a schedule after the nightly export, and alert when the export is late. The Oct 12 export never arrived in the sample data.
- **Sending approved quotes.** SAP stays read-only, so decide how an approved quote leaves the system (export, email, or a handoff to the team that enters it in SAP).
- **Notifications.** Tell approvers when a quote reaches them, and remind them before it goes stale.
- **Monitoring.** Track stock API failure rates, quotes waiting per approver, and rule reloads.
- **Run on the real clock.** Set `RIDGELINE_NOW=live`.

Questions for Ridgeline:

- Should the specialist who prepared a quote also give final approval, or should a second specialist check it?
- Is the sales operations director (U04) authorised to approve on behalf of any regional manager?
- Who approves when the VP is out?
- Is it intended that contract prices count towards the effective discount, pushing contract customers into higher approval tiers?
