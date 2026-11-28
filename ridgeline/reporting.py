"""Read-only access to the nightly reporting export.

The CSV export is copied into a local SQLite snapshot (our copy, never written
back anywhere). After the import the snapshot is only opened read-only.
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

SCHEMA = """
CREATE TABLE products (
    part_number TEXT PRIMARY KEY, description TEXT, category TEXT, unit TEXT,
    list_price TEXT NOT NULL, status TEXT, replaced_by TEXT, primary_warehouse TEXT);
CREATE TABLE customers (
    customer_id TEXT PRIMARY KEY, name TEXT, region TEXT, pricing_tier TEXT);
CREATE TABLE contract_prices (
    customer_id TEXT NOT NULL, part_number TEXT NOT NULL, contract_price TEXT NOT NULL,
    valid_from TEXT NOT NULL, valid_to TEXT NOT NULL);
CREATE INDEX ix_contract ON contract_prices (customer_id, part_number);
CREATE TABLE approvers (
    approver_id TEXT PRIMARY KEY, name TEXT, role TEXT, region TEXT,
    backup_approver_id TEXT, out_of_office_from TEXT, out_of_office_to TEXT);
CREATE TABLE export_metadata (key TEXT PRIMARY KEY, value TEXT);
"""

TABLES = ["products", "customers", "contract_prices", "approvers"]


def ensure_snapshot(csv_dir: Path, snapshot_dir: Path) -> Path:
    """Return the snapshot for the current export, building it if it doesn't exist yet.

    One file per export (named by exported_at), so running processes keep reading
    their file while a newer export gets its own. Never overwrites an open file.
    """
    meta = json.loads((csv_dir / "export_metadata.json").read_text(encoding="utf-8"))
    stamp = datetime.fromisoformat(meta["exported_at"]).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = snapshot_dir / f"reporting_snapshot_{stamp}.sqlite"
    if not path.exists():
        build_snapshot(csv_dir, path)
    return path


def build_snapshot(csv_dir: Path, db_path: Path) -> None:
    """Build a snapshot from the CSV export. Prices are stored as text to keep them exact."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_name(f"{db_path.stem}.{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        for table in TABLES:
            with open(csv_dir / f"{table}.csv", newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            if not rows:
                continue
            cols = list(rows[0].keys())
            con.executemany(
                f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [[r[c] or None for c in cols] for r in rows],
            )
        meta = json.loads((csv_dir / "export_metadata.json").read_text(encoding="utf-8"))
        con.execute("INSERT INTO export_metadata VALUES ('exported_at', ?)", (meta["exported_at"],))
        con.commit()
    finally:
        con.close()
    try:
        tmp.replace(db_path)
    except PermissionError:
        # Another process built the same snapshot first and has it open (Windows); theirs is identical.
        tmp.unlink(missing_ok=True)
        if not db_path.exists():
            raise


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    unit: str
    list_price: Decimal
    status: str
    replaced_by: str | None


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    region: str
    pricing_tier: str


@dataclass(frozen=True)
class ContractPrice:
    contract_price: Decimal
    valid_from: date
    valid_to: date


@dataclass(frozen=True)
class Approver:
    approver_id: str
    name: str
    role: str
    region: str
    backup_approver_id: str | None
    out_of_office_from: date | None
    out_of_office_to: date | None

    def is_out(self, today: date) -> bool:
        """Out-of-office dates are inclusive. A start with no end means out until further notice."""
        if self.out_of_office_from is None:
            return False
        end = self.out_of_office_to or date.max
        return self.out_of_office_from <= today <= end


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


class ReportingRepo:
    """Read-only queries against the snapshot."""

    def __init__(self, db_path: Path):
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        self._con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self._con.row_factory = sqlite3.Row

    def close(self) -> None:
        self._con.close()

    def exported_at(self) -> datetime:
        row = self._con.execute("SELECT value FROM export_metadata WHERE key='exported_at'").fetchone()
        return datetime.fromisoformat(row["value"])

    def get_customer(self, customer_id: str) -> Customer | None:
        r = self._con.execute("SELECT * FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
        return Customer(r["customer_id"], r["name"], r["region"], r["pricing_tier"]) if r else None

    def get_product(self, part_number: str) -> Product | None:
        r = self._con.execute("SELECT * FROM products WHERE part_number=?", (part_number,)).fetchone()
        if not r:
            return None
        return Product(r["part_number"], r["description"], r["unit"], Decimal(r["list_price"]),
                       r["status"], r["replaced_by"])

    def get_approvers(self) -> dict[str, Approver]:
        rows = self._con.execute("SELECT * FROM approvers").fetchall()
        return {r["approver_id"]: Approver(
            r["approver_id"], r["name"], r["role"], r["region"], r["backup_approver_id"],
            _d(r["out_of_office_from"]), _d(r["out_of_office_to"])) for r in rows}

    def get_contract_prices(self, customer_id: str, part_number: str) -> list[ContractPrice]:
        rows = self._con.execute(
            "SELECT contract_price, valid_from, valid_to FROM contract_prices "
            "WHERE customer_id=? AND part_number=? ORDER BY valid_from DESC",
            (customer_id, part_number),
        ).fetchall()
        return [ContractPrice(Decimal(r["contract_price"]), date.fromisoformat(r["valid_from"]),
                              date.fromisoformat(r["valid_to"])) for r in rows]
