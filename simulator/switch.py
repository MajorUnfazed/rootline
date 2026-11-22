"""Clearing switch ingestion pipeline for the Headwater banking simulator.

The switch is the only bridge between private bank records and the privacy-blind
graph. It supports a ``LEGACY`` mode that reproduces central-hub provenance
stripping and a ``PROVENANCE`` mode that attaches an opaque encrypted payload.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Iterable, Literal

from graph_engine.models import TransactionEdge
from graph_engine.repository import SQLiteGraphRepository
from simulator.bank_store import BankAccount, BankLedgerEntry, BankStore
from simulator.protocols import ProvenanceCrypto

MS_DAY: int = 86_400_000
SEVEN_DAYS_MS: int = 7 * MS_DAY

Mode = Literal["LEGACY", "PROVENANCE"]
VALID_MODES: frozenset[str] = frozenset({"LEGACY", "PROVENANCE"})

_TX_INSERT_SQL = """
INSERT INTO transaction_edges
    (utr_id, from_hash, to_hash, amount_paise, timestamp_ms, channel,
     origin_bank_id, encrypted_provenance)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

_LEDGER_INSERT_SQL = """
INSERT INTO bank_local_ledgers
    (utr_id, receiving_bank_id, visible_source_branch, amount_paise, timestamp_ms)
VALUES (?, ?, ?, ?, ?)
"""

_VALID_DISTINCT_GROUP_COLUMNS: frozenset[str] = frozenset({"from_hash", "to_hash"})
_VALID_DISTINCT_COUNTERPARTY_COLUMNS: frozenset[str] = frozenset(
    {"from_hash", "to_hash"}
)

_INITIATION_DISTRICT_CODES: dict[str, str] = {
    "TVM": "Thiruvananthapuram",
    "TRV": "Thiruvananthapuram",
    "CHN": "Chennai",
    "MAA": "Chennai",
    "BLR": "Bengaluru",
    "KOC": "Kochi",
    "COK": "Kochi",
    "BOM": "Mumbai",
    "MUM": "Mumbai",
    "DEL": "Delhi",
    "HYD": "Hyderabad",
    "PNQ": "Pune",
    "PUN": "Pune",
    "AMD": "Ahmedabad",
    "CCU": "Kolkata",
}

_RELATIONSHIP_UPSERT_SQL = """
INSERT INTO relationship_edges
    (from_hash, to_hash, tx_count, first_seen_ms, last_seen_ms, total_volume_paise)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(from_hash, to_hash) DO UPDATE SET
    tx_count = relationship_edges.tx_count + excluded.tx_count,
    first_seen_ms = MIN(relationship_edges.first_seen_ms, excluded.first_seen_ms),
    last_seen_ms = MAX(relationship_edges.last_seen_ms, excluded.last_seen_ms),
    total_volume_paise =
        relationship_edges.total_volume_paise + excluded.total_volume_paise
"""

_PROFILE_UPSERT_SQL = """
INSERT INTO node_profiles
    (account_hash, bank_id, in_degree_7d, out_degree_7d, is_supernode, status)
VALUES (?, ?, ?, ?, ?, 'CLEAN')
ON CONFLICT(account_hash) DO UPDATE SET
    bank_id = excluded.bank_id,
    in_degree_7d = excluded.in_degree_7d,
    out_degree_7d = excluded.out_degree_7d,
    is_supernode = excluded.is_supernode
"""


def infer_initiation_district(initiation_point_id: str) -> str:
    """Best-effort district inference from an initiation point identifier."""
    if not initiation_point_id:
        return "UNKNOWN"
    for token in re.split(r"[-_:./\s]+", initiation_point_id.upper()):
        district = _INITIATION_DISTRICT_CODES.get(token)
        if district is not None:
            return district
    return "UNKNOWN"


@dataclass(frozen=True, slots=True)
class Transfer:
    """A single interbank transfer submitted to the clearing switch."""

    utr_id: str
    from_account_id: str
    to_account_id: str
    amount_paise: int
    timestamp_ms: int
    channel: str
    initiation_point_id: str
    initiation_district: str | None = None


def _validate_transfer(transfer: Transfer) -> None:
    if not transfer.utr_id:
        raise ValueError("utr_id must be non-empty")
    if transfer.timestamp_ms < 0:
        raise ValueError(
            f"timestamp_ms must be non-negative, got {transfer.timestamp_ms}"
        )
    if transfer.amount_paise < 0:
        raise ValueError(
            f"amount_paise must be non-negative, got {transfer.amount_paise}"
        )
    if transfer.from_account_id == transfer.to_account_id:
        raise ValueError("sender and receiver accounts must differ")


class ClearingSwitch:
    """Ingests transfers into private ledgers and the blind graph simultaneously."""

    def __init__(
        self,
        repo: SQLiteGraphRepository,
        bank_store: BankStore,
        crypto: ProvenanceCrypto,
        supernode_threshold: int = 500,
        mode: Mode = "PROVENANCE",
    ) -> None:
        if supernode_threshold <= 0:
            raise ValueError(
                f"supernode_threshold must be positive, got {supernode_threshold}"
            )
        if bank_store.connection is not repo.connection:
            raise ValueError(
                "ClearingSwitch requires BankStore to share the repository connection"
            )
        self._repo = repo
        self._bank_store = bank_store
        self._crypto = crypto
        self._supernode_threshold = supernode_threshold
        self.mode = mode

    # ------------------------------------------------------------------
    # Public configuration / accessors
    # ------------------------------------------------------------------

    @property
    def repo(self) -> SQLiteGraphRepository:
        return self._repo

    @property
    def bank_store(self) -> BankStore:
        return self._bank_store

    @property
    def crypto(self) -> ProvenanceCrypto:
        return self._crypto

    @property
    def supernode_threshold(self) -> int:
        return self._supernode_threshold

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        normalized = value.upper() if isinstance(value, str) else value
        if normalized not in VALID_MODES:
            raise ValueError(
                f"Invalid mode {value!r}; expected one of {sorted(VALID_MODES)}"
            )
        self._mode = normalized

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------

    def process_transfer(
        self,
        utr_id: str,
        from_account_id: str,
        to_account_id: str,
        amount_paise: int,
        timestamp_ms: int,
        channel: str,
        initiation_point_id: str,
        initiation_district: str | None = None,
    ) -> TransactionEdge:
        """Process a single transfer through the clearing switch."""
        sender = self._bank_store.get_account(from_account_id)
        if sender is None:
            raise ValueError(f"Unknown sender account {from_account_id!r}")
        receiver = self._bank_store.get_account(to_account_id)
        if receiver is None:
            raise ValueError(f"Unknown receiver account {to_account_id!r}")

        transfer = Transfer(
            utr_id=utr_id,
            from_account_id=from_account_id,
            to_account_id=to_account_id,
            amount_paise=amount_paise,
            timestamp_ms=timestamp_ms,
            channel=channel,
            initiation_point_id=initiation_point_id,
            initiation_district=initiation_district,
        )
        _validate_transfer(transfer)
        if self._existing_utrs([utr_id]):
            raise ValueError(f"Duplicate utr_id {utr_id!r}")

        edge, ledger = self._prepare_transfer(transfer, sender, receiver)
        with self._repo.connection:
            self._insert_edges([edge])
            self._insert_ledgers([ledger])
            self._apply_relationships([edge])
            self._refresh_node_profiles(
                {edge.from_hash: sender.bank_id, edge.to_hash: receiver.bank_id},
                reference_ts=timestamp_ms,
            )
        return edge

    def process_batch(self, transfers: Iterable[Transfer | tuple]) -> int:
        """High-speed bulk ingestion path. Returns the number of transfers ingested."""
        items = [self._coerce_transfer(item) for item in transfers]
        if not items:
            return 0
        items.sort(key=lambda t: (t.timestamp_ms, t.utr_id))

        seen_utrs: set[str] = set()
        duplicate_utrs: set[str] = set()
        for item in items:
            if item.utr_id in seen_utrs:
                duplicate_utrs.add(item.utr_id)
            seen_utrs.add(item.utr_id)
        if duplicate_utrs:
            preview = ", ".join(repr(utr) for utr in sorted(duplicate_utrs)[:5])
            raise ValueError(f"Duplicate utr_id(s) in batch: {preview}")
        existing_utrs = self._existing_utrs(seen_utrs)
        if existing_utrs:
            preview = ", ".join(repr(utr) for utr in sorted(existing_utrs)[:5])
            raise ValueError(f"utr_id(s) already ingested: {preview}")

        account_ids: set[str] = set()
        for transfer in items:
            account_ids.add(transfer.from_account_id)
            account_ids.add(transfer.to_account_id)

        accounts = self._bank_store.get_accounts(account_ids)
        missing = sorted(account_ids - accounts.keys())
        if missing:
            preview = ", ".join(repr(account_id) for account_id in missing[:5])
            suffix = " ..." if len(missing) > 5 else ""
            raise ValueError(f"Unknown account(s) in batch: {preview}{suffix}")

        edges: list[TransactionEdge] = []
        ledgers: list[BankLedgerEntry] = []
        bank_ids_by_hash: dict[str, str] = {}
        for transfer in items:
            sender = accounts[transfer.from_account_id]
            receiver = accounts[transfer.to_account_id]
            edge, ledger = self._prepare_transfer(transfer, sender, receiver)
            edges.append(edge)
            ledgers.append(ledger)
            bank_ids_by_hash[edge.from_hash] = sender.bank_id
            bank_ids_by_hash[edge.to_hash] = receiver.bank_id

        with self._repo.connection:
            self._insert_edges(edges)
            self._insert_ledgers(ledgers)
            self._apply_relationships(edges)
            self._refresh_node_profiles(
                bank_ids_by_hash,
                reference_ts=max(transfer.timestamp_ms for transfer in items),
            )
        return len(edges)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_transfer(item: Transfer | tuple | list) -> Transfer:
        if isinstance(item, Transfer):
            transfer = item
        elif isinstance(item, (tuple, list)):
            transfer = Transfer(*item)
        else:
            raise TypeError(f"Unsupported batch item type: {type(item)!r}")
        _validate_transfer(transfer)
        return transfer

    def _existing_utrs(self, utr_ids: Iterable[str]) -> set[str]:
        unique_ids = list(dict.fromkeys(utr_ids))
        if not unique_ids:
            return set()
        connection = self._repo.connection
        found: set[str] = set()
        for start in range(0, len(unique_ids), 500):
            chunk = unique_ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            for table in ("transaction_edges", "bank_local_ledgers"):
                rows = connection.execute(
                    f"SELECT utr_id FROM {table} WHERE utr_id IN ({placeholders})",
                    chunk,
                )
                found.update(row[0] for row in rows)
        return found

    def _insert_edges(self, edges: list[TransactionEdge]) -> None:
        self._repo.connection.executemany(
            _TX_INSERT_SQL,
            (
                (
                    edge.utr_id,
                    edge.from_hash,
                    edge.to_hash,
                    edge.amount_paise,
                    edge.timestamp_ms,
                    edge.channel,
                    edge.origin_bank_id,
                    sqlite3.Binary(edge.encrypted_provenance),
                )
                for edge in edges
            ),
        )

    def _insert_ledgers(self, ledgers: list[BankLedgerEntry]) -> None:
        self._repo.connection.executemany(
            _LEDGER_INSERT_SQL,
            (
                (
                    entry.utr_id,
                    entry.receiving_bank_id,
                    entry.visible_source_branch,
                    entry.amount_paise,
                    entry.timestamp_ms,
                )
                for entry in ledgers
            ),
        )

    def _prepare_transfer(
        self,
        transfer: Transfer,
        sender: BankAccount,
        receiver: BankAccount,
    ) -> tuple[TransactionEdge, BankLedgerEntry]:
        initiation_district = transfer.initiation_district
        if initiation_district is None:
            initiation_district = infer_initiation_district(
                transfer.initiation_point_id
            )

        account_age_days = max(
            0, (transfer.timestamp_ms - sender.opened_at_ms) // MS_DAY
        )
        payload: dict[str, object] = {
            "home_branch_code": sender.home_branch_code,
            "branch_district": sender.branch_district,
            "initiation_point_id": transfer.initiation_point_id,
            "initiation_district": initiation_district,
            "account_age_days": account_age_days,
        }

        if self._mode == "PROVENANCE":
            encrypted_provenance = self._crypto.encrypt_provenance(
                transfer.utr_id, payload
            )
        else:
            encrypted_provenance = b""

        edge = TransactionEdge(
            utr_id=transfer.utr_id,
            from_hash=sender.account_hash,
            to_hash=receiver.account_hash,
            amount_paise=transfer.amount_paise,
            timestamp_ms=transfer.timestamp_ms,
            channel=transfer.channel,
            origin_bank_id=sender.bank_id,
            encrypted_provenance=encrypted_provenance,
        )
        ledger = BankLedgerEntry(
            utr_id=transfer.utr_id,
            receiving_bank_id=receiver.bank_id,
            visible_source_branch=f"{sender.bank_id}-CENTRAL-HUB",
            amount_paise=transfer.amount_paise,
            timestamp_ms=transfer.timestamp_ms,
        )
        return edge, ledger

    def _apply_relationships(self, edges: list[TransactionEdge]) -> None:
        aggregated: dict[tuple[str, str], list[int]] = {}
        for edge in edges:
            key = (edge.from_hash, edge.to_hash)
            bucket = aggregated.get(key)
            if bucket is None:
                aggregated[key] = [
                    1,
                    edge.timestamp_ms,
                    edge.timestamp_ms,
                    edge.amount_paise,
                ]
                continue
            bucket[0] += 1
            if edge.timestamp_ms < bucket[1]:
                bucket[1] = edge.timestamp_ms
            if edge.timestamp_ms > bucket[2]:
                bucket[2] = edge.timestamp_ms
            bucket[3] += edge.amount_paise

        rows = sorted(
            (
                from_hash,
                to_hash,
                tx_count,
                first_seen_ms,
                last_seen_ms,
                total_volume_paise,
            )
            for (from_hash, to_hash), (
                tx_count,
                first_seen_ms,
                last_seen_ms,
                total_volume_paise,
            ) in aggregated.items()
        )
        self._repo.connection.executemany(_RELATIONSHIP_UPSERT_SQL, rows)

    def _refresh_node_profiles(
        self,
        bank_ids_by_hash: dict[str, str],
        reference_ts: int,
    ) -> None:
        connection = self._repo.connection
        max_ts = connection.execute(
            "SELECT MAX(timestamp_ms) FROM transaction_edges"
        ).fetchone()[0]
        effective_ts = max(reference_ts, max_ts if max_ts is not None else reference_ts)

        bank_ids = dict(bank_ids_by_hash)
        hashes = set(bank_ids)
        for account_hash, bank_id in connection.execute(
            "SELECT account_hash, bank_id FROM node_profiles WHERE is_supernode = 1"
        ):
            hashes.add(account_hash)
            bank_ids.setdefault(account_hash, bank_id)
        if not hashes:
            return

        ordered_hashes = sorted(hashes)
        window_start = effective_ts - SEVEN_DAYS_MS
        in_counts = self._distinct_counterparties(
            "to_hash", "from_hash", ordered_hashes, window_start, effective_ts
        )
        out_counts = self._distinct_counterparties(
            "from_hash", "to_hash", ordered_hashes, window_start, effective_ts
        )

        rows = []
        for account_hash in ordered_hashes:
            in_degree = in_counts.get(account_hash, 0)
            out_degree = out_counts.get(account_hash, 0)
            rows.append(
                (
                    account_hash,
                    bank_ids[account_hash],
                    in_degree,
                    out_degree,
                    1 if in_degree >= self._supernode_threshold else 0,
                )
            )
        connection.executemany(_PROFILE_UPSERT_SQL, rows)

    def _distinct_counterparties(
        self,
        group_column: str,
        counterparty_column: str,
        hashes: list[str],
        start_ms: int,
        end_ms: int,
    ) -> dict[str, int]:
        if (
            group_column not in _VALID_DISTINCT_GROUP_COLUMNS
            or counterparty_column not in _VALID_DISTINCT_COUNTERPARTY_COLUMNS
            or group_column == counterparty_column
        ):
            raise ValueError("unsupported distinct-counterparty columns")
        counts: dict[str, int] = {}
        connection = self._repo.connection
        for start in range(0, len(hashes), 500):
            chunk = hashes[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            sql = (
                f"SELECT {group_column}, COUNT(DISTINCT {counterparty_column}) "
                f"FROM transaction_edges "
                f"WHERE {group_column} IN ({placeholders}) "
                f"AND timestamp_ms BETWEEN ? AND ? "
                f"GROUP BY {group_column}"
            )
            for account_hash, count in connection.execute(
                sql, (*chunk, start_ms, end_ms)
            ):
                counts[account_hash] = count
        return counts
