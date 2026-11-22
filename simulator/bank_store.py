"""Private per-bank ledger schema and store for the Headwater simulator.

These tables model isolated bank-internal databases. They are created in the
same SQLite database as the blind graph repository, but they are never exposed
to the graph engine: the clearing switch is the only component that reads them.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

BANK_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bank_accounts (
    account_id TEXT PRIMARY KEY,
    account_hash TEXT UNIQUE NOT NULL,
    bank_id TEXT NOT NULL,
    home_branch_code TEXT NOT NULL,
    branch_district TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    opened_at_ms INTEGER NOT NULL CHECK (opened_at_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_bank_accounts_bank_branch
    ON bank_accounts (bank_id, home_branch_code);

CREATE INDEX IF NOT EXISTS idx_bank_accounts_district
    ON bank_accounts (branch_district);

CREATE TABLE IF NOT EXISTS bank_local_ledgers (
    utr_id TEXT PRIMARY KEY,
    receiving_bank_id TEXT NOT NULL,
    visible_source_branch TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    timestamp_ms INTEGER NOT NULL CHECK (timestamp_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_ledger_receiving_time
    ON bank_local_ledgers (receiving_bank_id, timestamp_ms DESC);

CREATE INDEX IF NOT EXISTS idx_ledger_visible_branch
    ON bank_local_ledgers (visible_source_branch);
"""


@dataclass(frozen=True, slots=True)
class BankAccount:
    """A private bank-internal account record (KYC data never leaves the bank)."""

    account_id: str
    account_hash: str
    bank_id: str
    home_branch_code: str
    branch_district: str
    customer_name: str
    opened_at_ms: int


@dataclass(frozen=True, slots=True)
class BankLedgerEntry:
    """A single masked entry in a receiving bank's local statement."""

    utr_id: str
    receiving_bank_id: str
    visible_source_branch: str
    amount_paise: int
    timestamp_ms: int


class BankStore:
    """SQLite-backed store for private bank accounts and masked local ledgers.

    Pass the graph repository's ``connection`` so both schemas live in the same
    database file, or supply ``db_path`` for a standalone store.
    """

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self._owns_connection = connection is None
        if connection is not None:
            self._conn = connection
        else:
            self._conn = sqlite3.connect(str(db_path))
        self.init_schema()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(BANK_SCHEMA_SQL)

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()

    def __enter__(self) -> BankStore:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Private account records
    # ------------------------------------------------------------------

    def insert_account(self, account: BankAccount) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO bank_accounts "
                "(account_id, account_hash, bank_id, home_branch_code, "
                "branch_district, customer_name, opened_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    account.account_id,
                    account.account_hash,
                    account.bank_id,
                    account.home_branch_code,
                    account.branch_district,
                    account.customer_name,
                    account.opened_at_ms,
                ),
            )

    def insert_accounts(self, accounts: Iterable[BankAccount]) -> None:
        rows = (
            (
                a.account_id,
                a.account_hash,
                a.bank_id,
                a.home_branch_code,
                a.branch_district,
                a.customer_name,
                a.opened_at_ms,
            )
            for a in accounts
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO bank_accounts "
                "(account_id, account_hash, bank_id, home_branch_code, "
                "branch_district, customer_name, opened_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def get_account(self, account_id: str) -> BankAccount | None:
        row = self._conn.execute(
            "SELECT account_id, account_hash, bank_id, home_branch_code, "
            "branch_district, customer_name, opened_at_ms "
            "FROM bank_accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        return self._row_to_account(row)

    def get_account_by_hash(self, account_hash: str) -> BankAccount | None:
        row = self._conn.execute(
            "SELECT account_id, account_hash, bank_id, home_branch_code, "
            "branch_district, customer_name, opened_at_ms "
            "FROM bank_accounts WHERE account_hash = ?",
            (account_hash,),
        ).fetchone()
        return self._row_to_account(row)

    def get_accounts_at_branch(
        self, bank_id: str, home_branch_code: str
    ) -> list[BankAccount]:
        rows = self._conn.execute(
            "SELECT account_id, account_hash, bank_id, home_branch_code, "
            "branch_district, customer_name, opened_at_ms "
            "FROM bank_accounts WHERE bank_id = ? AND home_branch_code = ? "
            "ORDER BY account_id",
            (bank_id, home_branch_code),
        ).fetchall()
        return [account for row in rows if (account := self._row_to_account(row))]

    def get_accounts(self, account_ids: Iterable[str]) -> dict[str, BankAccount]:
        """Fetch many accounts in chunked ``IN`` queries (bulk ingestion path)."""
        unique_ids = list(dict.fromkeys(account_ids))
        accounts: dict[str, BankAccount] = {}
        for start in range(0, len(unique_ids), 500):
            chunk = unique_ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                "SELECT account_id, account_hash, bank_id, home_branch_code, "
                "branch_district, customer_name, opened_at_ms "
                f"FROM bank_accounts WHERE account_id IN ({placeholders})",
                chunk,
            ).fetchall()
            for row in rows:
                account = self._row_to_account(row)
                if account is not None:
                    accounts[account.account_id] = account
        return accounts

    # ------------------------------------------------------------------
    # Masked receiving-bank ledgers
    # ------------------------------------------------------------------

    def insert_ledger_entry(self, entry: BankLedgerEntry) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO bank_local_ledgers "
                "(utr_id, receiving_bank_id, visible_source_branch, "
                "amount_paise, timestamp_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.utr_id,
                    entry.receiving_bank_id,
                    entry.visible_source_branch,
                    entry.amount_paise,
                    entry.timestamp_ms,
                ),
            )

    def insert_ledger_entries(self, entries: Iterable[BankLedgerEntry]) -> None:
        rows = (
            (
                e.utr_id,
                e.receiving_bank_id,
                e.visible_source_branch,
                e.amount_paise,
                e.timestamp_ms,
            )
            for e in entries
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO bank_local_ledgers "
                "(utr_id, receiving_bank_id, visible_source_branch, "
                "amount_paise, timestamp_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                rows,
            )

    def get_ledger_entry(self, utr_id: str) -> BankLedgerEntry | None:
        row = self._conn.execute(
            "SELECT utr_id, receiving_bank_id, visible_source_branch, "
            "amount_paise, timestamp_ms "
            "FROM bank_local_ledgers WHERE utr_id = ?",
            (utr_id,),
        ).fetchone()
        if row is None:
            return None
        return BankLedgerEntry(
            utr_id=row[0],
            receiving_bank_id=row[1],
            visible_source_branch=row[2],
            amount_paise=row[3],
            timestamp_ms=row[4],
        )

    def get_ledger_entries_for_bank(
        self,
        receiving_bank_id: str,
        start_time_ms: int,
        end_time_ms: int,
    ) -> list[BankLedgerEntry]:
        rows = self._conn.execute(
            "SELECT utr_id, receiving_bank_id, visible_source_branch, "
            "amount_paise, timestamp_ms "
            "FROM bank_local_ledgers "
            "WHERE receiving_bank_id = ? AND timestamp_ms BETWEEN ? AND ? "
            "ORDER BY timestamp_ms DESC",
            (receiving_bank_id, start_time_ms, end_time_ms),
        ).fetchall()
        return [
            BankLedgerEntry(
                utr_id=row[0],
                receiving_bank_id=row[1],
                visible_source_branch=row[2],
                amount_paise=row[3],
                timestamp_ms=row[4],
            )
            for row in rows
        ]

    @staticmethod
    def _row_to_account(row: tuple | None) -> BankAccount | None:
        if row is None:
            return None
        return BankAccount(
            account_id=row[0],
            account_hash=row[1],
            bank_id=row[2],
            home_branch_code=row[3],
            branch_district=row[4],
            customer_name=row[5],
            opened_at_ms=row[6],
        )
