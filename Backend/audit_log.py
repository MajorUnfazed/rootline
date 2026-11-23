"""
Day 3 Deliverable: Tamper-Evident SHA-256 Hash-Chained Audit Log (Member 3)
Uses the same SQLite connection style as Member 2's SQLiteGraphRepository.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64  # Starting anchor hash before record #1

AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_ms INTEGER NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    target_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
"""


def _compute_entry_hash(
    timestamp_ms: int,
    actor_id: str,
    action: str,
    target_id: str,
    case_id: str,
    reason: str,
    prev_hash: str,
) -> str:
    """Deterministically computes SHA-256 over all fields + the previous row's hash."""
    canonical_payload = json.dumps(
        {
            "timestamp_ms": timestamp_ms,
            "actor_id": actor_id,
            "action": action,
            "target_id": target_id,
            "case_id": case_id,
            "reason": reason,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical_payload).hexdigest()


class HashChainedAuditLog:
    """Append-only SQLite audit ledger with cryptographic chain verification."""

    def __init__(
        self,
        db_path: str | Path = "headwater_aml.db",
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self._owns_connection = connection is None
        if connection is not None:
            self._conn = connection
        else:
            self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.init_schema()

    def init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(AUDIT_SCHEMA_SQL)

    def _get_latest_hash(self) -> str:
        row = self._conn.execute(
            "SELECT entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else GENESIS_HASH

    def log_event(
        self,
        *,
        actor_id: str,
        action: str,
        target_id: str,
        case_id: str = "N/A",
        reason: str = "",
        timestamp_ms: int | None = None,
    ) -> dict[str, Any]:
        """Appends a new hash-linked entry and returns the recorded entry dict."""
        ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)

        with self._conn:
            prev_hash = self._get_latest_hash()
            entry_hash = _compute_entry_hash(
                timestamp_ms=ts,
                actor_id=actor_id,
                action=action,
                target_id=target_id,
                case_id=case_id,
                reason=reason,
                prev_hash=prev_hash,
            )
            cursor = self._conn.execute(
                """
                INSERT INTO audit_logs
                (timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash),
            )
            record_id = cursor.lastrowid

        return {
            "id": record_id,
            "timestamp_ms": ts,
            "actor_id": actor_id,
            "action": action,
            "target_id": target_id,
            "case_id": case_id,
            "reason": reason,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
        }

    def verify_chain(self) -> dict[str, Any]:
        """
        Walks every row from id=1 to latest, recomputing SHA-256 hashes.
        Detects modified rows, broken prev_hash links, or deleted rows!
        """
        rows = self._conn.execute(
            """
            SELECT id, timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash
            FROM audit_logs
            ORDER BY id ASC
            """
        ).fetchall()

        expected_prev_hash = GENESIS_HASH
        latest_hash = GENESIS_HASH

        for index, row in enumerate(rows, start=1):
            rec_id, ts, actor, action, target, case_id, reason, prev_hash, stored_hash = row

            # 1. Check if a row was deleted (gap in auto-increment IDs) or prev_hash link broken
            if rec_id != index or prev_hash != expected_prev_hash:
                return {
                    "chain_valid": False,
                    "total_records": len(rows),
                    "latest_hash": latest_hash,
                    "tampered_record_id": rec_id,
                    "error": "Broken chain link or deleted audit record detected",
                }

            # 2. Recompute hash to check if any field inside this row was edited
            recomputed = _compute_entry_hash(ts, actor, action, target, case_id, reason, prev_hash)
            if recomputed != stored_hash:
                return {
                    "chain_valid": False,
                    "total_records": len(rows),
                    "latest_hash": latest_hash,
                    "tampered_record_id": rec_id,
                    "error": "Row content modified after creation (hash mismatch)",
                }

            expected_prev_hash = stored_hash
            latest_hash = stored_hash

        return {
            "chain_valid": True,
            "total_records": len(rows),
            "latest_hash": latest_hash,
            "tampered_record_id": None,
        }

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()


# =====================================================================
# Quick Self-Test (Run `python audit_log.py` to verify)
# =====================================================================
if __name__ == "__main__":
    # Use in-memory SQLite for a clean test
    audit = HashChainedAuditLog(":memory:")

    e1 = audit.log_event(
        actor_id="OFFICER_07",
        action="BREAK_GLASS_UNMASK",
        target_id="UTR987654321",
        case_id="CASE-2026-104",
        reason="Suspected layered mule transfer",
    )
    e2 = audit.log_event(
        actor_id="ADMIN_01",
        action="SWITCH_MODE_TOGGLE",
        target_id="PROVENANCE",
        reason="Enabled provenance tracking for demo",
    )

    print("Logged 2 events. Latest hash:", e2["entry_hash"][:24] + "...")
    print("Verification before tamper:", audit.verify_chain())

    # Simulate a corrupt admin editing record #1 in SQLite directly!
    with audit._conn:
        audit._conn.execute(
            "UPDATE audit_logs SET actor_id = 'UNKNOWN_USER' WHERE id = 1"
        )

    print("Verification AFTER tamper:", audit.verify_chain())