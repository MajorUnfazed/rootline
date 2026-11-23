from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64

AUDIT_PRAGMAS = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA temp_store=MEMORY;
PRAGMA cache_size=-64000;
PRAGMA busy_timeout=5000;
"""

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
    *,
    timestamp_ms: int,
    actor_id: str,
    action: str,
    target_id: str,
    case_id: str,
    reason: str,
    prev_hash: str,
) -> str:
    payload = {
        "timestamp_ms": timestamp_ms,
        "actor_id": actor_id,
        "action": action,
        "target_id": target_id,
        "case_id": case_id,
        "reason": reason,
        "prev_hash": prev_hash,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class HashChainedAuditLog:
    """Thread-safe, append-only SHA-256 hash-chained audit ledger."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        connection: sqlite3.Connection | None = None,
        lock: threading.RLock | None = None,
    ) -> None:
        self._lock = lock if lock is not None else threading.RLock()
        self._owns_conn = connection is None
        if connection is not None:
            self._conn = connection
        else:
            self._conn = sqlite3.connect(
                str(db_path), check_same_thread=False, isolation_level=None
            )
        with self._lock:
            self._conn.executescript(AUDIT_PRAGMAS)
            self._conn.executescript(AUDIT_SCHEMA_SQL)

    def close(self) -> None:
        if self._owns_conn:
            with self._lock:
                self._conn.close()

    def log_event(
        self,
        *,
        actor_id: str,
        action: str,
        target_id: str,
        case_id: str = "SYSTEM",
        reason: str = "",
        timestamp_ms: int | None = None,
    ) -> dict[str, Any]:
        ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
        with self._lock:
            already_in_tx = self._conn.in_transaction
            try:
                if not already_in_tx:
                    self._conn.execute("BEGIN IMMEDIATE")
                else:
                    self._conn.execute("SAVEPOINT audit_write")

                row = self._conn.execute(
                    "SELECT entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1"
                ).fetchone()
                prev_hash = row[0] if row else GENESIS_HASH

                entry_hash = _compute_entry_hash(
                    timestamp_ms=ts,
                    actor_id=actor_id,
                    action=action,
                    target_id=target_id,
                    case_id=case_id,
                    reason=reason,
                    prev_hash=prev_hash,
                )

                cur = self._conn.execute(
                    """
                    INSERT INTO audit_logs
                        (timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        actor_id,
                        action,
                        target_id,
                        case_id,
                        reason,
                        prev_hash,
                        entry_hash,
                    ),
                )
                record_id = cur.lastrowid

                if not already_in_tx:
                    self._conn.commit()
                else:
                    self._conn.execute("RELEASE SAVEPOINT audit_write")
            except Exception:
                if not already_in_tx:
                    if self._conn.in_transaction:
                        self._conn.rollback()
                else:
                    self._conn.execute("ROLLBACK TO SAVEPOINT audit_write")
                raise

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

    def list_entries(
        self, limit: int = 100, case_id: str | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if case_id:
                rows = self._conn.execute(
                    """
                    SELECT id, timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash
                    FROM audit_logs WHERE case_id = ? ORDER BY id DESC LIMIT ?
                    """,
                    (case_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash
                    FROM audit_logs ORDER BY id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [
            {
                "id": r[0],
                "timestamp_ms": r[1],
                "actor_id": r[2],
                "action": r[3],
                "target_id": r[4],
                "case_id": r[5],
                "reason": r[6],
                "prev_hash": r[7],
                "entry_hash": r[8],
            }
            for r in rows
        ]

    def verify_chain(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, timestamp_ms, actor_id, action, target_id, case_id, reason, prev_hash, entry_hash
                FROM audit_logs ORDER BY id ASC
                """
            ).fetchall()
            seq_row = self._conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'audit_logs'"
            ).fetchone()

        highest_seq = int(seq_row[0]) if seq_row and seq_row[0] is not None else 0
        total_records = len(rows)

        if total_records == 0:
            if highest_seq > 0:
                return {
                    "chain_valid": False,
                    "total_records": 0,
                    "latest_hash": GENESIS_HASH,
                    "tampered_record_id": 1,
                    "detail": f"All {highest_seq} audit records were deleted",
                }
            return {
                "chain_valid": True,
                "total_records": 0,
                "latest_hash": GENESIS_HASH,
                "tampered_record_id": None,
            }

        expected_prev = GENESIS_HASH
        expected_id = 1
        latest_hash = GENESIS_HASH

        for row in rows:
            (
                rec_id,
                ts,
                actor,
                action,
                target,
                case_id,
                reason,
                prev_hash,
                stored_hash,
            ) = row
            if rec_id != expected_id:
                return {
                    "chain_valid": False,
                    "total_records": total_records,
                    "latest_hash": latest_hash,
                    "tampered_record_id": expected_id,
                    "detail": f"Missing or deleted audit record at id={expected_id}",
                }
            if prev_hash != expected_prev:
                return {
                    "chain_valid": False,
                    "total_records": total_records,
                    "latest_hash": latest_hash,
                    "tampered_record_id": rec_id,
                    "detail": f"Broken prev_hash link at id={rec_id}",
                }
            recomputed = _compute_entry_hash(
                timestamp_ms=ts,
                actor_id=actor,
                action=action,
                target_id=target,
                case_id=case_id,
                reason=reason,
                prev_hash=prev_hash,
            )
            if not hmac.compare_digest(recomputed, stored_hash):
                return {
                    "chain_valid": False,
                    "total_records": total_records,
                    "latest_hash": latest_hash,
                    "tampered_record_id": rec_id,
                    "detail": f"Payload hash mismatch at id={rec_id}",
                }
            expected_prev = stored_hash
            latest_hash = stored_hash
            expected_id += 1

        max_id = rows[-1][0]
        if highest_seq > total_records or highest_seq > max_id:
            return {
                "chain_valid": False,
                "total_records": total_records,
                "latest_hash": latest_hash,
                "tampered_record_id": max_id + 1,
                "detail": f"Trailing audit record(s) deleted (expected {highest_seq}, found {total_records})",
            }

        return {
            "chain_valid": True,
            "total_records": total_records,
            "latest_hash": latest_hash,
            "tampered_record_id": None,
        }
