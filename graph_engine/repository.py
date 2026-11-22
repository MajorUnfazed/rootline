"""Repository abstraction and SQLite implementation for the blind transaction graph."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable, Protocol, runtime_checkable

from graph_engine.models import NodeProfile, RelationshipEdge, TransactionEdge

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS transaction_edges (
    utr_id TEXT PRIMARY KEY,
    from_hash TEXT NOT NULL,
    to_hash TEXT NOT NULL,
    amount_paise INTEGER NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('UPI', 'IMPS', 'NEFT', 'ATM_OUT', 'COUNTER')),
    origin_bank_id TEXT NOT NULL,
    encrypted_provenance BLOB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_to_time
    ON transaction_edges (to_hash, timestamp_ms DESC);

CREATE INDEX IF NOT EXISTS idx_tx_from_time
    ON transaction_edges (from_hash, timestamp_ms ASC);

CREATE TABLE IF NOT EXISTS relationship_edges (
    from_hash TEXT NOT NULL,
    to_hash TEXT NOT NULL,
    tx_count INTEGER NOT NULL,
    first_seen_ms INTEGER NOT NULL,
    last_seen_ms INTEGER NOT NULL,
    total_volume_paise INTEGER NOT NULL,
    PRIMARY KEY (from_hash, to_hash)
);

CREATE TABLE IF NOT EXISTS node_profiles (
    account_hash TEXT PRIMARY KEY,
    bank_id TEXT NOT NULL,
    in_degree_7d INTEGER NOT NULL,
    out_degree_7d INTEGER NOT NULL,
    is_supernode INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('CLEAN', 'WATCHLIST', 'FLAGGED_MULE'))
);
"""


@runtime_checkable
class GraphRepository(Protocol):
    """Read interface required by the temporal graph engine."""

    def get_incoming_edges(
        self,
        to_hash: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int | None = None,
    ) -> list[TransactionEdge]:
        """Return incoming edges to `to_hash` within [start_time_ms, end_time_ms],
        ordered by timestamp_ms DESC."""
        ...

    def get_outgoing_edges(
        self,
        from_hash: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int | None = None,
    ) -> list[TransactionEdge]:
        """Return outgoing edges from `from_hash` within [start_time_ms, end_time_ms],
        ordered by timestamp_ms ASC."""
        ...

    def get_relationship(
        self,
        from_hash: str,
        to_hash: str,
    ) -> RelationshipEdge | None:
        """Fetch aggregated relationship metadata for (from_hash, to_hash)."""
        ...

    def get_node_profile(
        self,
        account_hash: str,
    ) -> NodeProfile | None:
        """Fetch structural node profile for `account_hash`."""
        ...


class SQLiteGraphRepository:
    """Production SQLite implementation of GraphRepository using indexed range scans."""

    _SQL_INCOMING = (
        "SELECT utr_id, from_hash, to_hash, amount_paise, timestamp_ms, "
        "channel, origin_bank_id, encrypted_provenance "
        "FROM transaction_edges "
        "WHERE to_hash = ? AND timestamp_ms BETWEEN ? AND ? "
        "ORDER BY timestamp_ms DESC"
    )
    _SQL_INCOMING_LIMIT = _SQL_INCOMING + " LIMIT ?"

    _SQL_OUTGOING = (
        "SELECT utr_id, from_hash, to_hash, amount_paise, timestamp_ms, "
        "channel, origin_bank_id, encrypted_provenance "
        "FROM transaction_edges "
        "WHERE from_hash = ? AND timestamp_ms BETWEEN ? AND ? "
        "ORDER BY timestamp_ms ASC"
    )
    _SQL_OUTGOING_LIMIT = _SQL_OUTGOING + " LIMIT ?"

    _SQL_RELATIONSHIP = (
        "SELECT from_hash, to_hash, tx_count, first_seen_ms, last_seen_ms, total_volume_paise "
        "FROM relationship_edges "
        "WHERE from_hash = ? AND to_hash = ?"
    )

    _SQL_NODE_PROFILE = (
        "SELECT account_hash, bank_id, in_degree_7d, out_degree_7d, is_supernode, status "
        "FROM node_profiles "
        "WHERE account_hash = ?"
    )

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        connection: sqlite3.Connection | None = None,
        init_schema: bool = True,
    ) -> None:
        self._owns_connection = connection is None
        if connection is not None:
            self._conn = connection
            self._db_path = ":external:"
        else:
            self._db_path = str(db_path)
            self._conn = sqlite3.connect(self._db_path)
            self._configure_connection()

        if init_schema:
            self.init_schema()

    def _configure_connection(self) -> None:
        if self._db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA temp_store=MEMORY;")
        self._conn.execute("PRAGMA cache_size=-64000;")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        if self._owns_connection:
            self._conn.close()

    def __enter__(self) -> SQLiteGraphRepository:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Write helpers for ingestion, fixtures, and benchmarks
    # ------------------------------------------------------------------

    def insert_transaction(self, edge: TransactionEdge) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO transaction_edges "
                "(utr_id, from_hash, to_hash, amount_paise, timestamp_ms, channel, "
                "origin_bank_id, encrypted_provenance) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    edge.utr_id,
                    edge.from_hash,
                    edge.to_hash,
                    edge.amount_paise,
                    edge.timestamp_ms,
                    edge.channel,
                    edge.origin_bank_id,
                    sqlite3.Binary(edge.encrypted_provenance),
                ),
            )

    def insert_transactions(self, edges: Iterable[TransactionEdge]) -> None:
        rows = (
            (
                e.utr_id,
                e.from_hash,
                e.to_hash,
                e.amount_paise,
                e.timestamp_ms,
                e.channel,
                e.origin_bank_id,
                sqlite3.Binary(e.encrypted_provenance),
            )
            for e in edges
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO transaction_edges "
                "(utr_id, from_hash, to_hash, amount_paise, timestamp_ms, channel, "
                "origin_bank_id, encrypted_provenance) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def upsert_relationship(self, rel: RelationshipEdge) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO relationship_edges "
                "(from_hash, to_hash, tx_count, first_seen_ms, last_seen_ms, total_volume_paise) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(from_hash, to_hash) DO UPDATE SET "
                "tx_count = excluded.tx_count, "
                "first_seen_ms = excluded.first_seen_ms, "
                "last_seen_ms = excluded.last_seen_ms, "
                "total_volume_paise = excluded.total_volume_paise",
                (
                    rel.from_hash,
                    rel.to_hash,
                    rel.tx_count,
                    rel.first_seen_ms,
                    rel.last_seen_ms,
                    rel.total_volume_paise,
                ),
            )

    def upsert_relationships(self, rels: Iterable[RelationshipEdge]) -> None:
        rows = (
            (
                r.from_hash,
                r.to_hash,
                r.tx_count,
                r.first_seen_ms,
                r.last_seen_ms,
                r.total_volume_paise,
            )
            for r in rels
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO relationship_edges "
                "(from_hash, to_hash, tx_count, first_seen_ms, last_seen_ms, total_volume_paise) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(from_hash, to_hash) DO UPDATE SET "
                "tx_count = excluded.tx_count, "
                "first_seen_ms = excluded.first_seen_ms, "
                "last_seen_ms = excluded.last_seen_ms, "
                "total_volume_paise = excluded.total_volume_paise",
                rows,
            )

    def upsert_node_profile(self, profile: NodeProfile) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO node_profiles "
                "(account_hash, bank_id, in_degree_7d, out_degree_7d, is_supernode, status) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(account_hash) DO UPDATE SET "
                "bank_id = excluded.bank_id, "
                "in_degree_7d = excluded.in_degree_7d, "
                "out_degree_7d = excluded.out_degree_7d, "
                "is_supernode = excluded.is_supernode, "
                "status = excluded.status",
                (
                    profile.account_hash,
                    profile.bank_id,
                    profile.in_degree_7d,
                    profile.out_degree_7d,
                    1 if profile.is_supernode else 0,
                    profile.status,
                ),
            )

    def upsert_node_profiles(self, profiles: Iterable[NodeProfile]) -> None:
        rows = (
            (
                p.account_hash,
                p.bank_id,
                p.in_degree_7d,
                p.out_degree_7d,
                1 if p.is_supernode else 0,
                p.status,
            )
            for p in profiles
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO node_profiles "
                "(account_hash, bank_id, in_degree_7d, out_degree_7d, is_supernode, status) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(account_hash) DO UPDATE SET "
                "bank_id = excluded.bank_id, "
                "in_degree_7d = excluded.in_degree_7d, "
                "out_degree_7d = excluded.out_degree_7d, "
                "is_supernode = excluded.is_supernode, "
                "status = excluded.status",
                rows,
            )

    # ------------------------------------------------------------------
    # GraphRepository read methods
    # ------------------------------------------------------------------

    def get_incoming_edges(
        self,
        to_hash: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int | None = None,
    ) -> list[TransactionEdge]:
        if start_time_ms > end_time_ms:
            return []
        if limit is not None:
            rows = self._conn.execute(
                self._SQL_INCOMING_LIMIT,
                (to_hash, start_time_ms, end_time_ms, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                self._SQL_INCOMING,
                (to_hash, start_time_ms, end_time_ms),
            ).fetchall()

        return [
            TransactionEdge(
                utr_id=r[0],
                from_hash=r[1],
                to_hash=r[2],
                amount_paise=r[3],
                timestamp_ms=r[4],
                channel=r[5],
                origin_bank_id=r[6],
                encrypted_provenance=bytes(r[7]),
            )
            for r in rows
        ]

    def get_outgoing_edges(
        self,
        from_hash: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int | None = None,
    ) -> list[TransactionEdge]:
        if start_time_ms > end_time_ms:
            return []
        if limit is not None:
            rows = self._conn.execute(
                self._SQL_OUTGOING_LIMIT,
                (from_hash, start_time_ms, end_time_ms, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                self._SQL_OUTGOING,
                (from_hash, start_time_ms, end_time_ms),
            ).fetchall()

        return [
            TransactionEdge(
                utr_id=r[0],
                from_hash=r[1],
                to_hash=r[2],
                amount_paise=r[3],
                timestamp_ms=r[4],
                channel=r[5],
                origin_bank_id=r[6],
                encrypted_provenance=bytes(r[7]),
            )
            for r in rows
        ]

    def get_relationship(
        self,
        from_hash: str,
        to_hash: str,
    ) -> RelationshipEdge | None:
        row = self._conn.execute(
            self._SQL_RELATIONSHIP,
            (from_hash, to_hash),
        ).fetchone()
        if row is None:
            return None
        return RelationshipEdge(
            from_hash=row[0],
            to_hash=row[1],
            tx_count=row[2],
            first_seen_ms=row[3],
            last_seen_ms=row[4],
            total_volume_paise=row[5],
        )

    def get_node_profile(
        self,
        account_hash: str,
    ) -> NodeProfile | None:
        row = self._conn.execute(
            self._SQL_NODE_PROFILE,
            (account_hash,),
        ).fetchone()
        if row is None:
            return None
        return NodeProfile(
            account_hash=row[0],
            bank_id=row[1],
            in_degree_7d=row[2],
            out_degree_7d=row[3],
            is_supernode=bool(row[4]),
            status=row[5],
        )
