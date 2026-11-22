"""IBM Anti-Money Laundering (AML) evaluation harness for Headwater Temporal Graph Engine.

Supports both:
1. Full-scale real Kaggle / Hugging Face IBM AML datasets (e.g., 5.08M-row `HI-Small_Trans.csv`),
   with cached SQLite ingestion, multi-currency USD normalization, automatic ground-truth chain
   extraction from `Is Laundering == 1` when `Patterns.txt` is absent, 72h vs 168h comparison,
   failure-mode diagnostics, and multi-suspect campaign verification.
2. Self-test mode (`--synthetic-ibm-format`) emitting authentic IBM-format CSV + Patterns.txt
   into a temporary directory and verifying the exact same parser/evaluator end-to-end.

Usage:
    python benchmarks/eval_ibm_aml.py --synthetic-ibm-format
    python benchmarks/eval_ibm_aml.py --trans-csv .cache_data/ibm_aml_hf/HI-Small_Trans.csv --compare-168h
    python benchmarks/eval_ibm_aml.py --trans-csv HI-Small_Trans.csv --patterns-txt HI-Small_Patterns.txt
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Allow running directly as `python benchmarks/eval_ibm_aml.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graph_engine import (  # noqa: E402
    CASH_BREAK_CHANNELS,
    InvestigationConfig,
    InvestigationResult,
    SQLiteGraphRepository,
    investigate,
    investigate_campaign,
)

MS_HOUR = 3_600_000
MS_DAY = 24 * MS_HOUR

IBM_PAYMENT_FORMAT_TO_CHANNEL: dict[str, str] = {
    "ACH": "NEFT",
    "Wire": "IMPS",
    "Cheque": "NEFT",
    "Credit Card": "UPI",
    "Cash": "COUNTER",
    "Reinvestment": "NEFT",
    "Bitcoin": "IMPS",
}

# Approximate USD conversion rates aligned to the IBM HI-Small synthetic world (Sept 2022)
# so cross-currency hops normalize cleanly into integer USD cents (base unit = 1 cent).
IBM_FX_TO_USD: dict[str, float] = {
    "US Dollar": 1.0,
    "Euro": 1.1718,
    "UK Pound": 1.2917,
    "Swiss Franc": 1.0940,
    "Canadian Dollar": 0.7580,
    "Australian Dollar": 0.7077,
    "Yuan": 0.1493,
    "Yen": 0.00949,
    "Rupee": 0.01362,
    "Ruble": 0.01285,
    "Shekel": 0.2961,
    "Saudi Riyal": 0.2666,
    "Brazil Real": 0.1771,
    "Mexican Peso": 0.0473,
    "Bitcoin": 11882.59,
}

IBM_CSV_HEADER = [
    "Timestamp",
    "From Bank",
    "Account",
    "To Bank",
    "Account",
    "Amount Received",
    "Receiving Currency",
    "Amount Paid",
    "Payment Currency",
    "Payment Format",
    "Is Laundering",
]

OPAQUE_IBM_PROVENANCE = sqlite3.Binary(b"\x1b\x4d\x00\x01ibm-aml-sealed-provenance")

# Tables created WITHOUT secondary indexes for fast bulk ingestion; indexes created after load.
_BULK_TABLES_SQL = """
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

_POST_LOAD_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_tx_to_time
    ON transaction_edges (to_hash, timestamp_ms DESC);

CREATE INDEX IF NOT EXISTS idx_tx_from_time
    ON transaction_edges (from_hash, timestamp_ms ASC);
"""


@dataclass(frozen=True, slots=True)
class LaunderingEdgeRecord:
    """Single ground-truth laundering edge (kept strictly outside graph_engine DB)."""

    utr_id: str
    from_hash: str
    to_hash: str
    amount_paise: int
    timestamp_ms: int
    channel: str


@dataclass(frozen=True, slots=True)
class PatternGroundTruth:
    """Ground-truth laundering attempt extracted from Patterns.txt or Is Laundering == 1."""

    pattern_id: int
    typology: str
    origin_hashes: frozenset[str]
    terminal_suspect_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    pattern_nodes: frozenset[str]
    gt_edges: tuple[LaunderingEdgeRecord, ...] = ()
    hop_span: int = 1
    duration_ms: int = 0


def hash_ibm_account(bank: str, account: str) -> str:
    """Deterministically salt-hash an IBM (bank, account) identifier."""
    raw = f"{bank.strip()}:{account.strip()}"
    return "ibm_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def parse_ibm_timestamp_ms(raw_ts: str) -> int:
    """Parse IBM AML timestamps ('YYYY/MM/DD HH:MM' or ISO variants) into epoch ms."""
    s = raw_ts.strip()
    for fmt in ("%Y/%m/%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized IBM timestamp format: {raw_ts!r}")


def map_ibm_channel(payment_format: str) -> str:
    return IBM_PAYMENT_FORMAT_TO_CHANNEL.get(payment_format.strip(), "IMPS")


def convert_to_usd_cents(amount: float, currency: str) -> int:
    """Convert raw IBM currency amount into unified integer USD cents (>= 1)."""
    rate = IBM_FX_TO_USD.get(currency.strip(), 1.0)
    return max(1, int(round(amount * rate * 100.0)))


def _verify_ibm_header(header: list[str] | None, csv_path: Path) -> None:
    if header is None or len(header) < 11:
        raise ValueError(f"Invalid IBM Trans.csv header in {csv_path}: {header!r}")
    # Positional verification: index 2 = From Account, index 4 = To Account (both named 'Account'
    # in raw Kaggle/HF CSV, or 'Account' / 'Account.1' in pandas-exported CSVs).
    if header[0].strip() != "Timestamp" or "Account" not in header[2] or "Account" not in header[4]:
        raise ValueError(f"Unexpected IBM Trans.csv columns in {csv_path}: {header!r}")


def parse_ibm_csv_to_sqlite(
    csv_path: Path,
    db_path: Path,
    *,
    supernode_in_degree_threshold: int = 500,
    rebuild_db: bool = True,
    gt_sidecar_path: Path | None = None,
) -> tuple[SQLiteGraphRepository, dict[str, object], list[LaunderingEdgeRecord]]:
    """Ingest full-scale IBM AML Trans.csv into a schema-exact SQLiteGraphRepository.

    ZERO DATA LEAKAGE: `Is Laundering` is NEVER stored in the SQLite database. It is only
    collected into the returned `laundering_edges` list (and optional JSON sidecar) for
    post-ingestion ground-truth evaluation.
    """
    sidecar = gt_sidecar_path or db_path.with_suffix(".gt.json")

    if not rebuild_db and db_path.exists() and sidecar.exists():
        meta_raw = json.loads(sidecar.read_text(encoding="utf-8"))
        laund_edges = [
            LaunderingEdgeRecord(
                utr_id=e[0],
                from_hash=e[1],
                to_hash=e[2],
                amount_paise=e[3],
                timestamp_ms=e[4],
                channel=e[5],
            )
            for e in meta_raw["laundering_edges"]
        ]
        meta = dict(meta_raw["stats"])
        meta["reused_cache"] = True
        repo = SQLiteGraphRepository(db_path, init_schema=False)
        return repo, meta, laund_edges

    # Remove stale DB files before fresh build
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    t_start = time.perf_counter()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=MEMORY;")
    conn.execute("PRAGMA synchronous=OFF;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-256000;")
    conn.executescript(_BULK_TABLES_SQL)

    ts_cache: dict[str, int] = {}
    acct_hash_cache: dict[str, str] = {}
    acct_bank: dict[str, str] = {}
    currency_counts: Counter[str] = Counter()
    format_counts: Counter[str] = Counter()
    laundering_edges: list[LaunderingEdgeRecord] = []

    def _fast_hash(bank: str, acct: str) -> str:
        raw = f"{bank}:{acct}"
        cached = acct_hash_cache.get(raw)
        if cached is not None:
            return cached
        h = "ibm_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        acct_hash_cache[raw] = h
        acct_bank[h] = bank
        return h

    def _fast_ts(raw_ts: str) -> int:
        cached = ts_cache.get(raw_ts)
        if cached is not None:
            return cached
        val = parse_ibm_timestamp_ms(raw_ts)
        ts_cache[raw_ts] = val
        return val

    total_rows = 0
    min_ts_ms: int | None = None
    max_ts_ms: int | None = None
    batch_limit = 50_000
    tx_batch: list[tuple[object, ...]] = []
    fx_get = IBM_FX_TO_USD.get
    ch_get = IBM_PAYMENT_FORMAT_TO_CHANNEL.get

    t_load_start = time.perf_counter()
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        _verify_ibm_header(header, csv_path)

        for idx, row in enumerate(reader, start=1):
            if len(row) < 11:
                continue
            ts_ms = _fast_ts(row[0])
            if min_ts_ms is None or ts_ms < min_ts_ms:
                min_ts_ms = ts_ms
            if max_ts_ms is None or ts_ms > max_ts_ms:
                max_ts_ms = ts_ms

            from_bank = row[1]
            from_hash = _fast_hash(from_bank, row[2])
            to_hash = _fast_hash(row[3], row[4])

            pay_cur = row[8]
            currency_counts[pay_cur] += 1
            amt_str = row[7] if row[7] else row[5]
            amt_paise = max(1, int(round(float(amt_str) * fx_get(pay_cur, 1.0) * 100.0)))

            pay_fmt = row[9]
            format_counts[pay_fmt] += 1
            channel = ch_get(pay_fmt, "IMPS")

            utr_id = f"IBM_TX_{idx:08d}"
            tx_batch.append(
                (utr_id, from_hash, to_hash, amt_paise, ts_ms, channel, from_bank, OPAQUE_IBM_PROVENANCE)
            )
            total_rows += 1

            # Ground truth kept strictly outside SQLite (zero leakage to graph_engine)
            if row[10] == "1":
                laundering_edges.append(
                    LaunderingEdgeRecord(
                        utr_id=utr_id,
                        from_hash=from_hash,
                        to_hash=to_hash,
                        amount_paise=amt_paise,
                        timestamp_ms=ts_ms,
                        channel=channel,
                    )
                )

            if len(tx_batch) >= batch_limit:
                with conn:
                    conn.executemany(
                        "INSERT INTO transaction_edges VALUES (?,?,?,?,?,?,?,?)",
                        tx_batch,
                    )
                tx_batch.clear()

    if tx_batch:
        with conn:
            conn.executemany(
                "INSERT INTO transaction_edges VALUES (?,?,?,?,?,?,?,?)",
                tx_batch,
            )
        tx_batch.clear()

    load_sec = time.perf_counter() - t_load_start

    # Build relationship_edges in SQLite C-engine via GROUP BY
    t_agg_start = time.perf_counter()
    with conn:
        conn.execute(
            "INSERT INTO relationship_edges "
            "(from_hash, to_hash, tx_count, first_seen_ms, last_seen_ms, total_volume_paise) "
            "SELECT from_hash, to_hash, COUNT(*), MIN(timestamp_ms), MAX(timestamp_ms), SUM(amount_paise) "
            "FROM transaction_edges GROUP BY from_hash, to_hash"
        )

    # Compute 7-day peak window in-degree/out-degree per account (first 7d vs final 7d)
    # so supernodes active in either half of the dataset are accurately classified.
    t_min = min_ts_ms or 0
    t_max = max_ts_ms or 0
    first_7d_end = t_min + 7 * MS_DAY
    final_7d_start = t_max - 7 * MS_DAY

    in_deg_7d: dict[str, int] = {}
    for acct, d1, d2 in conn.execute(
        "SELECT to_hash, "
        "SUM(CASE WHEN timestamp_ms <= ? THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN timestamp_ms >= ? THEN 1 ELSE 0 END) "
        "FROM transaction_edges GROUP BY to_hash",
        (first_7d_end, final_7d_start),
    ):
        in_deg_7d[acct] = max(d1, d2)

    out_deg_7d: dict[str, int] = {}
    for acct, d1, d2 in conn.execute(
        "SELECT from_hash, "
        "SUM(CASE WHEN timestamp_ms <= ? THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN timestamp_ms >= ? THEN 1 ELSE 0 END) "
        "FROM transaction_edges GROUP BY from_hash",
        (first_7d_end, final_7d_start),
    ):
        out_deg_7d[acct] = max(d1, d2)

    supernode_count = 0
    profile_batch: list[tuple[object, ...]] = []
    for acct_h, bank_id in acct_bank.items():
        ind = in_deg_7d.get(acct_h, 0)
        outd = out_deg_7d.get(acct_h, 0)
        is_sn = 1 if ind >= supernode_in_degree_threshold else 0
        if is_sn:
            supernode_count += 1
        profile_batch.append((acct_h, bank_id, ind, outd, is_sn, "CLEAN"))
        if len(profile_batch) >= batch_limit:
            with conn:
                conn.executemany(
                    "INSERT INTO node_profiles VALUES (?,?,?,?,?,?)",
                    profile_batch,
                )
            profile_batch.clear()
    if profile_batch:
        with conn:
            conn.executemany(
                "INSERT INTO node_profiles VALUES (?,?,?,?,?,?)",
                profile_batch,
            )
        profile_batch.clear()

    agg_sec = time.perf_counter() - t_agg_start

    # Create exact composite indexes AFTER bulk load
    t_idx_start = time.perf_counter()
    with conn:
        conn.executescript(_POST_LOAD_INDEXES_SQL)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("ANALYZE;")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    idx_sec = time.perf_counter() - t_idx_start

    total_sec = time.perf_counter() - t_start
    db_size_mb = os.path.getsize(db_path) / (1024 * 1024)

    stats: dict[str, object] = {
        "total_rows": total_rows,
        "unique_accounts": len(acct_bank),
        "supernode_count": supernode_count,
        "supernode_threshold": supernode_in_degree_threshold,
        "laundering_rows": len(laundering_edges),
        "currencies": dict(currency_counts.most_common()),
        "payment_formats": dict(format_counts.most_common()),
        "load_sec": round(load_sec, 2),
        "agg_sec": round(agg_sec, 2),
        "index_sec": round(idx_sec, 2),
        "total_build_sec": round(total_sec, 2),
        "db_size_mb": round(db_size_mb, 2),
        "reused_cache": False,
    }

    sidecar.write_text(
        json.dumps(
            {
                "stats": stats,
                "laundering_edges": [
                    [e.utr_id, e.from_hash, e.to_hash, e.amount_paise, e.timestamp_ms, e.channel]
                    for e in laundering_edges
                ],
            }
        ),
        encoding="utf-8",
    )

    conn.close()
    repo = SQLiteGraphRepository(db_path, init_schema=False)
    return repo, stats, laundering_edges


def _normalize_typology(raw_header: str) -> str:
    after_dash = raw_header.split("-", 1)[1].strip() if "-" in raw_header else raw_header.strip()
    return after_dash.split(":", 1)[0].strip().upper()


def parse_ibm_patterns(patterns_path: Path) -> list[PatternGroundTruth]:
    """Parse IBM Patterns.txt blocks into structured PatternGroundTruth entries."""
    patterns: list[PatternGroundTruth] = []
    current_typology: str | None = None
    current_edges: list[LaunderingEdgeRecord] = []
    pattern_idx = 0
    edge_seq = 0

    def _finalize_block(typology: str, edges: list[LaunderingEdgeRecord]) -> None:
        nonlocal pattern_idx
        if not edges:
            return
        pattern_idx += 1
        edges.sort(key=lambda e: e.timestamp_ms)

        nodes: set[str] = set()
        in_counts: dict[str, int] = {}
        out_counts: dict[str, int] = {}
        for e in edges:
            nodes.add(e.from_hash)
            nodes.add(e.to_hash)
            out_counts[e.from_hash] = out_counts.get(e.from_hash, 0) + 1
            in_counts[e.to_hash] = in_counts.get(e.to_hash, 0) + 1

        zero_in = {n for n in nodes if in_counts.get(n, 0) == 0}
        zero_out = {n for n in nodes if out_counts.get(n, 0) == 0}

        if typology == "CYCLE":
            origin_hashes = frozenset({edges[0].from_hash})
            if zero_out:
                sink = next(iter(sorted(zero_out)))
                sink_edges = [e for e in edges if e.to_hash == sink]
                latest = max(sink_edges, key=lambda e: e.timestamp_ms)
                terminal_suspect = sink
                anchor_time_ms = latest.timestamp_ms
                anchor_amount = latest.amount_paise
            else:
                latest = edges[-1]
                terminal_suspect = latest.to_hash
                anchor_time_ms = latest.timestamp_ms
                anchor_amount = latest.amount_paise
        elif typology in ("FAN-IN", "SCATTER-GATHER"):
            origin_hashes = frozenset(zero_in) if zero_in else frozenset({edges[0].from_hash})
            sink_candidates = list(zero_out) if zero_out else list(nodes)
            terminal_suspect = max(
                sink_candidates,
                key=lambda n: (
                    in_counts.get(n, 0),
                    max((e.timestamp_ms for e in edges if e.to_hash == n), default=0),
                ),
            )
            incoming_to_sink = [e for e in edges if e.to_hash == terminal_suspect]
            anchor_time_ms = max(e.timestamp_ms for e in incoming_to_sink)
            anchor_amount = sum(e.amount_paise for e in incoming_to_sink)
        else:
            origin_hashes = frozenset(zero_in) if zero_in else frozenset({edges[0].from_hash})
            if zero_out:
                leaf_edges = [e for e in edges if e.to_hash in zero_out]
                latest = max(leaf_edges, key=lambda e: e.timestamp_ms)
            else:
                latest = edges[-1]
            terminal_suspect = latest.to_hash
            anchor_time_ms = latest.timestamp_ms
            anchor_amount = latest.amount_paise

        duration_ms = max(e.timestamp_ms for e in edges) - min(e.timestamp_ms for e in edges)
        patterns.append(
            PatternGroundTruth(
                pattern_id=pattern_idx,
                typology=typology,
                origin_hashes=origin_hashes,
                terminal_suspect_hash=terminal_suspect,
                anchor_time_ms=anchor_time_ms,
                anchor_amount_paise=max(1, anchor_amount),
                pattern_nodes=frozenset(nodes),
                gt_edges=tuple(edges),
                hop_span=len(edges),
                duration_ms=duration_ms,
            )
        )

    with patterns_path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("BEGIN LAUNDERING ATTEMPT"):
                current_typology = _normalize_typology(line)
                current_edges = []
            elif line.startswith("END LAUNDERING ATTEMPT"):
                if current_typology is not None:
                    _finalize_block(current_typology, current_edges)
                current_typology = None
                current_edges = []
            elif current_typology is not None:
                parts = next(csv.reader([line]))
                if len(parts) < 11:
                    continue
                edge_seq += 1
                ts_ms = parse_ibm_timestamp_ms(parts[0])
                src = hash_ibm_account(parts[1], parts[2])
                dst = hash_ibm_account(parts[3], parts[4])
                amt_paid = float(parts[7]) if parts[7].strip() else float(parts[5])
                amt_paise = convert_to_usd_cents(amt_paid, parts[8])
                current_edges.append(
                    LaunderingEdgeRecord(
                        utr_id=f"PAT_E_{edge_seq}",
                        from_hash=src,
                        to_hash=dst,
                        amount_paise=amt_paise,
                        timestamp_ms=ts_ms,
                        channel=map_ibm_channel(parts[9]),
                    )
                )

    return patterns


def _has_directed_cycle(edges: list[LaunderingEdgeRecord]) -> bool:
    adj: dict[str, list[str]] = {}
    nodes: set[str] = set()
    for e in edges:
        adj.setdefault(e.from_hash, []).append(e.to_hash)
        nodes.add(e.from_hash)
        nodes.add(e.to_hash)

    color: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    for start in nodes:
        if color.get(start, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        color[start] = 1
        while stack:
            u, idx = stack[-1]
            nbrs = adj.get(u, ())
            if idx < len(nbrs):
                stack[-1] = (u, idx + 1)
                v = nbrs[idx]
                c = color.get(v, 0)
                if c == 1:
                    return True
                if c == 0:
                    color[v] = 1
                    stack.append((v, 0))
            else:
                color[u] = 2
                stack.pop()
    return False


def _reverse_causal_ancestors(
    edges: list[LaunderingEdgeRecord],
    target: str,
    anchor_time_ms: int,
    *,
    skew_ms: int = 10_000,
) -> tuple[set[str], dict[str, int]]:
    """Return `(ancestors, min_hops_to_target)` reachable backward causally inside `edges`."""
    rev_adj: dict[str, list[LaunderingEdgeRecord]] = {}
    for e in edges:
        rev_adj.setdefault(e.to_hash, []).append(e)

    # Track best (latest) arrival timestamp allowed at each node per hop depth
    ancestors: set[str] = set()
    min_hops: dict[str, int] = {}
    queue: deque[tuple[str, int, int, frozenset[str]]] = deque()
    queue.append((target, anchor_time_ms, 0, frozenset({target})))
    visited_states: dict[str, int] = {target: anchor_time_ms}

    while queue:
        node, t_limit, depth, path_nodes = queue.popleft()
        if depth >= 15:
            continue
        for e in rev_adj.get(node, ()):
            if e.timestamp_ms > t_limit + skew_ms:
                continue
            src = e.from_hash
            ancestors.add(src)
            if src not in min_hops or depth + 1 < min_hops[src]:
                min_hops[src] = depth + 1
            if src in path_nodes:
                continue
            prev_best = visited_states.get(src)
            if prev_best is None or e.timestamp_ms > prev_best:
                visited_states[src] = e.timestamp_ms
                queue.append((src, e.timestamp_ms, depth + 1, path_nodes | {src}))

    return ancestors, min_hops


def extract_ground_truth_from_laundering_edges(
    laundering_edges: list[LaunderingEdgeRecord],
) -> tuple[list[PatternGroundTruth], dict[str, object]]:
    """Extract multi-hop ground-truth laundering chains directly from `Is Laundering == 1` edges.

    Partitions non-self-loop laundering edges into weakly connected components, filters to
    components with >= 2 edges and >= 2 distinct accounts, extracts terminal suspect anchors
    and causal origin accounts, and classifies each component's structural typology.
    """
    non_self = [e for e in laundering_edges if e.from_hash != e.to_hash]

    # Union-Find for weakly connected components
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for e in non_self:
        parent.setdefault(e.from_hash, e.from_hash)
        parent.setdefault(e.to_hash, e.to_hash)
        union(e.from_hash, e.to_hash)

    comp_edges: dict[str, list[LaunderingEdgeRecord]] = {}
    for e in non_self:
        root = find(e.from_hash)
        comp_edges.setdefault(root, []).append(e)

    patterns: list[PatternGroundTruth] = []
    typology_counts: Counter[str] = Counter()
    hop_counts: Counter[int] = Counter()
    durations_hours: list[float] = []
    skipped_single_edge = 0
    pattern_idx = 0

    for root in sorted(comp_edges.keys()):
        edges = sorted(comp_edges[root], key=lambda e: (e.timestamp_ms, e.utr_id))
        nodes: set[str] = set()
        in_deg: dict[str, int] = {}
        out_deg: dict[str, int] = {}
        for e in edges:
            nodes.add(e.from_hash)
            nodes.add(e.to_hash)
            out_deg[e.from_hash] = out_deg.get(e.from_hash, 0) + 1
            in_deg[e.to_hash] = in_deg.get(e.to_hash, 0) + 1

        if len(edges) < 2 or len(nodes) < 2:
            skipped_single_edge += 1
            continue

        # Terminal suspect anchor = latest-timestamp laundering edge's recipient, time, amount
        latest_edge = edges[-1]
        terminal_suspect = latest_edge.to_hash
        anchor_time_ms = latest_edge.timestamp_ms
        anchor_amount_paise = latest_edge.amount_paise

        is_cyclic = _has_directed_cycle(edges)
        zero_in = {n for n in nodes if in_deg.get(n, 0) == 0}
        zero_out = {n for n in nodes if out_deg.get(n, 0) == 0}
        max_in = max(in_deg.values(), default=0)
        max_out = max(out_deg.values(), default=0)

        ancestors, min_hops = _reverse_causal_ancestors(edges, terminal_suspect, anchor_time_ms)
        if not ancestors:
            continue

        if is_cyclic:
            typology = "CYCLE"
            # For cycles, earliest sender in component (or zero_in feeding the cycle)
            causal_zero_in = zero_in & ancestors
            origin_hashes = (
                frozenset(causal_zero_in)
                if causal_zero_in
                else frozenset({edges[0].from_hash})
            )
        else:
            causal_zero_in = zero_in & ancestors
            if causal_zero_in:
                origin_hashes = frozenset(causal_zero_in)
            else:
                # Earliest causal ancestor if a component had no zero-in ancestor
                earliest_src = min(
                    (e for e in edges if e.from_hash in ancestors),
                    key=lambda e: e.timestamp_ms,
                ).from_hash
                origin_hashes = frozenset({earliest_src})

            if max_in >= 2 and max_out >= 2:
                typology = "SCATTER_GATHER"
            elif max_in >= 2 and len(zero_in) >= 2:
                typology = "FAN_IN"
            elif max_out >= 2 and len(zero_out) >= 2:
                typology = "FAN_OUT"
            else:
                typology = "LINEAR_CHAIN"

        # Compute minimum hop distance from any true origin to terminal suspect
        origin_hops = [min_hops[o] for o in origin_hashes if o in min_hops]
        hop_span = min(origin_hops) if origin_hops else 1
        duration_ms = max(e.timestamp_ms for e in edges) - min(e.timestamp_ms for e in edges)

        pattern_idx += 1
        typology_counts[typology] += 1
        hop_counts[hop_span] += 1
        durations_hours.append(duration_ms / MS_HOUR)

        patterns.append(
            PatternGroundTruth(
                pattern_id=pattern_idx,
                typology=typology,
                origin_hashes=origin_hashes,
                terminal_suspect_hash=terminal_suspect,
                anchor_time_ms=anchor_time_ms,
                anchor_amount_paise=max(1, anchor_amount_paise),
                pattern_nodes=frozenset(nodes),
                gt_edges=tuple(edges),
                hop_span=hop_span,
                duration_ms=duration_ms,
            )
        )

    extraction_stats: dict[str, object] = {
        "total_laundering_edges": len(laundering_edges),
        "non_self_edges": len(non_self),
        "total_components": len(comp_edges),
        "skipped_single_edge_components": skipped_single_edge,
        "multi_hop_components": len(patterns),
        "typology_counts": dict(typology_counts.most_common()),
        "hop_distribution": dict(sorted(hop_counts.items())),
        "median_duration_h": round(statistics.median(durations_hours), 2) if durations_hours else 0.0,
        "p90_duration_h": (
            round(sorted(durations_hours)[int(0.9 * (len(durations_hours) - 1))], 2)
            if durations_hours
            else 0.0
        ),
        "max_duration_h": round(max(durations_hours), 2) if durations_hours else 0.0,
    }
    return patterns, extraction_stats


def _diagnose_failure_mode(
    repo: SQLiteGraphRepository,
    gt: PatternGroundTruth,
    result: InvestigationResult,
    cfg: InvestigationConfig,
) -> str:
    """Categorize why a true origin was missed in Top-10 using the ground-truth component edges."""
    if not gt.gt_edges:
        return "PRUNED_BY_BEAM_OR_RANK"

    # Build reverse adjacency of ONLY the ground-truth laundering edges
    rev_adj: dict[str, list[LaunderingEdgeRecord]] = {}
    for e in gt.gt_edges:
        rev_adj.setdefault(e.to_hash, []).append(e)

    # 1. Check if ANY causal laundering path from a true origin reaches terminal_suspect
    #    within `lookback_window_ms` per hop (ignoring depth/supernode/amount).
    def _find_gt_paths(
        max_gap_ms: int | None,
        max_hops: int | None,
        block_supernodes: bool,
        enforce_amount_dust: bool,
        block_cash_intermediate: bool,
    ) -> list[list[LaunderingEdgeRecord]]:
        found: list[list[LaunderingEdgeRecord]] = []
        stack: list[tuple[str, int, int, list[LaunderingEdgeRecord], frozenset[str]]] = [
            (gt.terminal_suspect_hash, gt.anchor_time_ms, gt.anchor_amount_paise, [], frozenset({gt.terminal_suspect_hash}))
        ]
        steps = 0
        while stack and steps < 5_000 and len(found) < 5:
            steps += 1
            node, t_last, amt_target, edges_so_far, visited = stack.pop()
            if block_supernodes:
                prof = repo.get_node_profile(node)
                if prof is not None and prof.is_supernode:
                    continue
            if max_hops is not None and len(edges_so_far) >= max_hops:
                continue

            for e in rev_adj.get(node, ()):
                if e.timestamp_ms > t_last + cfg.clock_skew_buffer_ms:
                    continue
                if max_gap_ms is not None and (t_last - e.timestamp_ms) > max_gap_ms:
                    continue
                if enforce_amount_dust:
                    if e.amount_paise < amt_target * cfg.min_amount_ratio:
                        continue
                    ratio = e.amount_paise / max(1, amt_target)
                    if ratio < 0.15 or ratio > 6.5:
                        continue

                new_edges = edges_so_far + [e]
                src = e.from_hash
                if src in gt.origin_hashes:
                    if block_supernodes:
                        src_prof = repo.get_node_profile(src)
                        if src_prof is not None and src_prof.is_supernode:
                            continue
                    found.append(new_edges)
                    continue
                if block_cash_intermediate and e.channel in CASH_BREAK_CHANNELS:
                    continue
                if src in visited:
                    continue
                stack.append((src, e.timestamp_ms, e.amount_paise, new_edges, visited | {src}))
        return found

    # Stepwise constraint ablation on the exact ground-truth subgraph:
    paths_within_window = _find_gt_paths(
        max_gap_ms=cfg.lookback_window_ms,
        max_hops=None,
        block_supernodes=False,
        enforce_amount_dust=False,
        block_cash_intermediate=False,
    )
    if not paths_within_window:
        return "EXCEEDED_LOOKBACK_WINDOW"

    paths_within_depth = _find_gt_paths(
        max_gap_ms=cfg.lookback_window_ms,
        max_hops=cfg.max_depth,
        block_supernodes=False,
        enforce_amount_dust=False,
        block_cash_intermediate=False,
    )
    if not paths_within_depth:
        return "EXCEEDED_MAX_DEPTH"

    paths_no_supernode = _find_gt_paths(
        max_gap_ms=cfg.lookback_window_ms,
        max_hops=cfg.max_depth,
        block_supernodes=True,
        enforce_amount_dust=False,
        block_cash_intermediate=False,
    )
    if not paths_no_supernode:
        return "SUPERNODE_BLOCKED"

    # Check if an intermediate Cash (COUNTER) hop halted upstream traversal before reaching origin
    paths_no_cash_break = _find_gt_paths(
        max_gap_ms=cfg.lookback_window_ms,
        max_hops=cfg.max_depth,
        block_supernodes=True,
        enforce_amount_dust=False,
        block_cash_intermediate=True,
    )
    if not paths_no_cash_break:
        return "CASH_BREAK_INTERMEDIATE"

    paths_amount_ok = _find_gt_paths(
        max_gap_ms=cfg.lookback_window_ms,
        max_hops=cfg.max_depth,
        block_supernodes=True,
        enforce_amount_dust=True,
        block_cash_intermediate=True,
    )
    if not paths_amount_ok:
        return "AMOUNT_OR_DUST_MISMATCH"

    return "PRUNED_BY_BEAM_OR_RANK"


def _ranked_predicted_origins(
    result: InvestigationResult,
    *,
    include_cycle_nodes: bool = False,
) -> list[tuple[str, float]]:
    """Produce a deduplicated, confidence-ranked list of predicted origin hashes combining
    consolidated `convergent_origins`, ranked `paths`, and (for CYCLE topology evaluation)
    nodes from detected closed cycles—strictly blind without using any ground-truth labels."""
    best_by_origin: dict[str, float] = {}

    for co in result.convergent_origins:
        existing = best_by_origin.get(co.origin_hash)
        if existing is None or co.combined_confidence > existing:
            best_by_origin[co.origin_hash] = co.combined_confidence

    cycle_path_conf: dict[str, float] = {}
    for path in result.paths:
        if not path.edges:
            continue
        origin = path.edges[0].from_hash
        existing = best_by_origin.get(origin)
        if existing is None or path.confidence > existing:
            best_by_origin[origin] = path.confidence
        if "CYCLE_DETECTED" in path.flags:
            cycle_path_conf[path.edges[0].utr_id] = max(
                cycle_path_conf.get(path.edges[0].utr_id, 0.0),
                path.confidence,
            )

    if include_cycle_nodes and result.cycles_detected:
        top_conf = result.paths[0].confidence if result.paths else 0.5
        for cyc in result.cycles_detected:
            cyc_conf = cycle_path_conf.get(cyc.closing_utr_id, top_conf)
            for node in cyc.cycle_nodes:
                existing = best_by_origin.get(node)
                if existing is None or cyc_conf > existing:
                    best_by_origin[node] = cyc_conf

    return sorted(best_by_origin.items(), key=lambda kv: (-kv[1], kv[0]))


def evaluate_patterns(
    repo: SQLiteGraphRepository,
    patterns: list[PatternGroundTruth],
    *,
    lookback_hours: int = 72,
    max_depth: int = 5,
    beam_width: int = 25,
    diagnose_failures: bool = False,
) -> tuple[dict[str, dict[str, float]], Counter[str], list[InvestigationConfig]]:
    """Run `investigate()` on every ground-truth pattern and compute metrics per typology + overall."""
    by_typology: dict[str, list[dict[str, object]]] = {}
    failure_modes: Counter[str] = Counter()
    configs_used: list[InvestigationConfig] = []

    lookback_ms = lookback_hours * MS_HOUR

    for gt in patterns:
        cfg = InvestigationConfig(
            suspect_hash=gt.terminal_suspect_hash,
            anchor_time_ms=gt.anchor_time_ms,
            anchor_amount_paise=gt.anchor_amount_paise,
            lookback_window_ms=lookback_ms,
            max_depth=max_depth,
            beam_width=beam_width,
        )
        configs_used.append(cfg)
        res = investigate(repo, cfg)
        ranked = _ranked_predicted_origins(
            res,
            include_cycle_nodes=(gt.typology == "CYCLE"),
        )

        rank: int | None = None
        for idx, (origin_hash, _score) in enumerate(ranked, start=1):
            if origin_hash in gt.origin_hashes:
                rank = idx
                break

        if diagnose_failures and (rank is None or rank > 10):
            reason = _diagnose_failure_mode(repo, gt, res, cfg)
            failure_modes[reason] += 1

        true_confs: list[float] = []
        fp_confs: list[float] = []
        for co in res.convergent_origins:
            if co.origin_hash in gt.origin_hashes:
                true_confs.append(co.combined_confidence)
        for p in res.paths:
            if not p.edges:
                continue
            origin = p.edges[0].from_hash
            if origin in gt.origin_hashes:
                true_confs.append(p.confidence)
            elif origin not in gt.pattern_nodes:
                fp_confs.append(p.confidence)

        rec = {
            "rank": rank,
            "latency_ms": res.metrics.elapsed_ms,
            "nodes_expanded": res.metrics.nodes_expanded,
            "edges_scanned": res.metrics.edges_scanned,
            "true_confs": true_confs,
            "fp_confs": fp_confs,
        }
        by_typology.setdefault(gt.typology, []).append(rec)

    def _aggregate(records: list[dict[str, object]]) -> dict[str, float]:
        n = len(records)
        if n == 0:
            return {
                "count": 0.0,
                "recall_1": 0.0,
                "recall_5": 0.0,
                "recall_10": 0.0,
                "mrr": 0.0,
                "median_ms": 0.0,
                "p95_ms": 0.0,
                "mean_nodes": 0.0,
                "mean_edges": 0.0,
                "fp_margin": 0.0,
            }
        r1 = sum(1 for r in records if r["rank"] == 1) / n
        r5 = sum(1 for r in records if r["rank"] is not None and int(r["rank"]) <= 5) / n
        r10 = sum(1 for r in records if r["rank"] is not None and int(r["rank"]) <= 10) / n
        mrr = sum((1.0 / int(r["rank"])) for r in records if r["rank"] is not None) / n

        latencies = sorted(float(r["latency_ms"]) for r in records)
        median_ms = statistics.median(latencies)
        p95_idx = min(len(latencies) - 1, max(0, int(round(0.95 * (len(latencies) - 1)))))
        p95_ms = latencies[p95_idx]

        mean_nodes = sum(int(r["nodes_expanded"]) for r in records) / n
        mean_edges = sum(int(r["edges_scanned"]) for r in records) / n

        all_true = [c for r in records for c in r["true_confs"]]  # type: ignore[union-attr]
        all_fp = [c for r in records for c in r["fp_confs"]]  # type: ignore[union-attr]
        mean_true = sum(all_true) / len(all_true) if all_true else 0.0
        mean_fp = sum(all_fp) / len(all_fp) if all_fp else 0.0

        return {
            "count": float(n),
            "recall_1": r1,
            "recall_5": r5,
            "recall_10": r10,
            "mrr": mrr,
            "median_ms": median_ms,
            "p95_ms": p95_ms,
            "mean_nodes": mean_nodes,
            "mean_edges": mean_edges,
            "fp_margin": mean_true - mean_fp,
        }

    summary: dict[str, dict[str, float]] = {}
    all_records: list[dict[str, object]] = []
    for typ in sorted(by_typology.keys()):
        recs = by_typology[typ]
        summary[typ] = _aggregate(recs)
        all_records.extend(recs)
    summary["OVERALL"] = _aggregate(all_records)
    return summary, failure_modes, configs_used


def print_evaluation_report(
    summary: dict[str, dict[str, float]],
    *,
    dataset_label: str,
    total_edges: int,
    lookback_hours: int,
    build_info: str,
) -> None:
    width = 124
    print("=" * width)
    print(f"HEADWATER IBM AML EVALUATION REPORT (lookback={lookback_hours}h)")
    print("=" * width)
    print(f"Dataset: {dataset_label} | Edges: {total_edges:,} | {build_info}")
    print("-" * width)
    print(
        f"{'Typology':<16} | {'Count':>5} | {'Rec@1':>7} | {'Rec@5':>7} | "
        f"{'Rec@10':>7} | {'MRR':>6} | {'Med ms':>7} | {'P95 ms':>7} | "
        f"{'Nodes':>7} | {'Edges':>8} | {'FP Margin':>9}"
    )
    print("-" * width)
    for key in [k for k in summary if k != "OVERALL"] + ["OVERALL"]:
        if key == "OVERALL":
            print("-" * width)
        m = summary[key]
        print(
            f"{key:<16} | {int(m['count']):>5} | {m['recall_1']:>6.1%} | {m['recall_5']:>6.1%} | "
            f"{m['recall_10']:>6.1%} | {m['mrr']:>6.3f} | {m['median_ms']:>7.2f} | "
            f"{m['p95_ms']:>7.2f} | {m['mean_nodes']:>7.1f} | {m['mean_edges']:>8.1f} | "
            f"{m['fp_margin']:>+9.4f}"
        )
    print("=" * width)


def print_failure_modes(failure_modes: Counter[str], total_evaluated: int) -> None:
    total_missed = sum(failure_modes.values())
    print()
    print("=" * 84)
    print(f"FAILURE-MODE DIAGNOSTIC BREAKDOWN (Top-10 Misses: {total_missed} / {total_evaluated})")
    print("=" * 84)
    if total_missed == 0:
        print("  Zero misses outside Top-10.")
    else:
        print(f"{'Failure Category':<34} | {'Count':>7} | {'Share of Misses':>16} | {'Share of All':>12}")
        print("-" * 84)
        for cat, cnt in failure_modes.most_common():
            print(
                f"{cat:<34} | {cnt:>7} | {cnt / total_missed:>15.1%} | {cnt / max(1, total_evaluated):>11.1%}"
            )
    print("=" * 84)


def generate_synthetic_ibm_dataset(
    out_dir: Path,
    *,
    num_background_edges: int = 32_000,
    patterns_per_typology: int = 10,
    seed: int = 2026,
) -> tuple[Path, Path]:
    """Generate authentic IBM AML-format Trans.csv (30k+ edges) and Patterns.txt (40 attempts)."""
    rng = random.Random(seed)
    csv_path = out_dir / "Synthetic_HI-Small_Trans.csv"
    patterns_path = out_dir / "Synthetic_HI-Small_Patterns.txt"

    base_dt = datetime(2022, 9, 1, 0, 0, tzinfo=timezone.utc)
    banks = ["001", "002", "003", "004", "005", "006", "011", "012"]
    formats = ["ACH", "Wire", "Cheque", "Credit Card"]

    def fmt_ts(dt: datetime) -> str:
        return dt.strftime("%Y/%m/%d %H:%M")

    bg_accounts = [(banks[i % len(banks)], f"BG{i:07X}") for i in range(2_400)]
    supernodes = [("001", "MERCH_SUPER_1"), ("002", "MERCH_SUPER_2")]
    all_rows: list[list[str]] = []

    for sn_bank, sn_acct in supernodes:
        for _ in range(350):
            c_bank, c_acct = bg_accounts[rng.randrange(len(bg_accounts))]
            dt = base_dt + timedelta(minutes=rng.randint(0, 14 * 24 * 60))
            amt = round(rng.uniform(15.0, 600.0), 2)
            all_rows.append(
                [fmt_ts(dt), c_bank, c_acct, sn_bank, sn_acct, f"{amt:.2f}", "US Dollar", f"{amt:.2f}", "US Dollar", "Credit Card", "0"]
            )

    recurring_pairs: list[tuple[tuple[str, str], tuple[str, str]]] = []
    for _ in range(3_500):
        comm = rng.randrange(12)
        start = comm * 200
        a = bg_accounts[start + rng.randrange(200)]
        b = bg_accounts[start + rng.randrange(200)]
        if a == b:
            b = bg_accounts[start + ((rng.randrange(199) + 1) % 200)]
        recurring_pairs.append((a, b))

    for _ in range(num_background_edges - 700):
        (fb, fa), (tb, ta) = recurring_pairs[rng.randrange(len(recurring_pairs))]
        dt = base_dt + timedelta(minutes=rng.randint(0, 14 * 24 * 60))
        amt = round(rng.uniform(50.0, 4_500.0), 2)
        pf = formats[rng.randrange(len(formats))]
        all_rows.append(
            [fmt_ts(dt), fb, fa, tb, ta, f"{amt:.2f}", "US Dollar", f"{amt:.2f}", "US Dollar", pf, "0"]
        )

    pattern_blocks: list[str] = []
    acct_counter = 0

    def new_acct(prefix: str) -> tuple[str, str]:
        nonlocal acct_counter
        acct_counter += 1
        return banks[acct_counter % len(banks)], f"{prefix}{acct_counter:06X}"

    def add_distractors(suspect: tuple[str, str], anchor_dt: datetime, base_amt: float) -> None:
        sb, sa = suspect
        for _ in range(2):
            db, da = bg_accounts[rng.randrange(len(bg_accounts))]
            d_amt = round(base_amt * rng.uniform(0.35, 0.85), 2)
            for k in range(6):
                hist_dt = anchor_dt - timedelta(days=45 - k * 8, hours=rng.randint(12, 36))
                all_rows.append(
                    [fmt_ts(hist_dt), db, da, sb, sa, f"{d_amt:.2f}", "US Dollar", f"{d_amt:.2f}", "US Dollar", "ACH", "0"]
                )
            recent_dt = anchor_dt - timedelta(hours=rng.randint(18, 52))
            all_rows.append(
                [fmt_ts(recent_dt), db, da, sb, sa, f"{d_amt:.2f}", "US Dollar", f"{d_amt:.2f}", "US Dollar", "ACH", "0"]
            )

    typologies = ("FAN-OUT", "FAN-IN", "SCATTER-GATHER", "CYCLE")
    for typology in typologies:
        for p_idx in range(patterns_per_typology):
            anchor_dt = base_dt + timedelta(days=10, hours=p_idx * 8 + rng.randint(1, 5))
            block_rows: list[list[str]] = []

            if typology == "FAN-OUT":
                origin = new_acct("FO_ORG_")
                leg_amt = round(rng.uniform(2_000.0, 8_000.0), 2)
                leaves: list[tuple[str, str]] = []
                for k in range(4):
                    mid = new_acct("FO_MID_")
                    leaf = new_acct("FO_LEAF_")
                    leaves.append(leaf)
                    t1 = anchor_dt - timedelta(minutes=25 - k * 2)
                    t2 = anchor_dt - timedelta(minutes=10 - k * 2)
                    amt2 = round(leg_amt * 0.98, 2)
                    block_rows.extend([
                        [fmt_ts(t1), origin[0], origin[1], mid[0], mid[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"],
                        [fmt_ts(t2), mid[0], mid[1], leaf[0], leaf[1], f"{amt2:.2f}", "US Dollar", f"{amt2:.2f}", "US Dollar", "Wire", "1"],
                    ])
                add_distractors(leaves[-1], anchor_dt, leg_amt)

            elif typology == "FAN-IN":
                sink = new_acct("FI_SNK_")
                leg_amt = round(rng.uniform(2_000.0, 5_000.0), 2)
                for k in range(4):
                    src = new_acct("FI_SRC_")
                    mid = new_acct("FI_MID_")
                    t1 = anchor_dt - timedelta(minutes=28 - k * 2)
                    t2 = anchor_dt - timedelta(minutes=12 - k * 2)
                    amt_in = round(leg_amt * 1.01, 2)
                    block_rows.extend([
                        [fmt_ts(t1), src[0], src[1], mid[0], mid[1], f"{amt_in:.2f}", "US Dollar", f"{amt_in:.2f}", "US Dollar", "Wire", "1"],
                        [fmt_ts(t2), mid[0], mid[1], sink[0], sink[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"],
                    ])
                add_distractors(sink, anchor_dt, leg_amt * 4)

            elif typology == "SCATTER-GATHER":
                origin = new_acct("SG_ORG_")
                sink = new_acct("SG_SNK_")
                leg_amt = round(rng.uniform(2_500.0, 6_000.0), 2)
                for k in range(4):
                    relay = new_acct("SG_REL_")
                    t1 = anchor_dt - timedelta(minutes=24 - k * 2)
                    t2 = anchor_dt - timedelta(minutes=10 - k * 2)
                    amt2 = round(leg_amt * 0.99, 2)
                    block_rows.extend([
                        [fmt_ts(t1), origin[0], origin[1], relay[0], relay[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"],
                        [fmt_ts(t2), relay[0], relay[1], sink[0], sink[1], f"{amt2:.2f}", "US Dollar", f"{amt2:.2f}", "US Dollar", "Wire", "1"],
                    ])
                add_distractors(sink, anchor_dt, leg_amt * 4)

            else:
                a = new_acct("CY_A_")
                b = new_acct("CY_B_")
                c = new_acct("CY_C_")
                exit_h = new_acct("CY_H_")
                amt = round(rng.uniform(4_000.0, 12_000.0), 2)
                hops = [
                    (a, b, amt, anchor_dt - timedelta(minutes=25)),
                    (b, c, round(amt * 0.995, 2), anchor_dt - timedelta(minutes=18)),
                    (c, a, round(amt * 0.990, 2), anchor_dt - timedelta(minutes=11)),
                    (a, exit_h, round(amt * 0.985, 2), anchor_dt - timedelta(minutes=3)),
                ]
                for src, dst, h_amt, h_dt in hops:
                    block_rows.append(
                        [fmt_ts(h_dt), src[0], src[1], dst[0], dst[1], f"{h_amt:.2f}", "US Dollar", f"{h_amt:.2f}", "US Dollar", "Wire", "1"]
                    )
                add_distractors(exit_h, anchor_dt, amt)

            all_rows.extend(block_rows)
            lines = [f"BEGIN LAUNDERING ATTEMPT - {typology}: Synthetic case {p_idx + 1}"]
            lines.extend(",".join(row) for row in block_rows)
            lines.append(f"END LAUNDERING ATTEMPT - {typology}")
            pattern_blocks.append("\n".join(lines))

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(IBM_CSV_HEADER)
        writer.writerows(all_rows)

    patterns_path.write_text("\n\n".join(pattern_blocks) + "\n", encoding="utf-8")
    return csv_path, patterns_path


def _deterministic_sample(
    patterns: list[PatternGroundTruth],
    max_patterns: int,
    seed: int = 42,
) -> list[PatternGroundTruth]:
    if max_patterns <= 0 or len(patterns) <= max_patterns:
        return patterns
    rng = random.Random(seed)
    indices = sorted(rng.sample(range(len(patterns)), max_patterns))
    return [patterns[i] for i in indices]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate Headwater Temporal Graph Engine on IBM AML dataset (synthetic or full 5.08M-row real CSV)."
    )
    parser.add_argument(
        "--synthetic-ibm-format",
        action="store_true",
        help="Generate synthetic IBM-format CSV (30k+ edges) + Patterns.txt (40 attempts) in temp dir and evaluate.",
    )
    parser.add_argument("--trans-csv", type=Path, help="Path to IBM HI-Small_Trans.csv")
    parser.add_argument(
        "--patterns-txt",
        type=Path,
        default=None,
        help="Optional path to IBM HI-Small_Patterns.txt (auto-extracts from Is Laundering==1 if omitted)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".cache_data/ibm_hi_small.db"),
        help="Cached SQLite DB path for real CSV ingestion (default: .cache_data/ibm_hi_small.db)",
    )
    parser.add_argument(
        "--rebuild-db",
        action="store_true",
        help="Force rebuilding the cached SQLite DB even if it already exists",
    )
    parser.add_argument(
        "--max-patterns",
        type=int,
        default=None,
        help="Optional deterministic sample cap on evaluated patterns (0 = evaluate all)",
    )
    parser.add_argument(
        "--supernode-threshold",
        type=int,
        default=None,
        help="7-day in-degree threshold for supernodes (default: 200 synthetic, 500 real)",
    )
    parser.add_argument(
        "--compare-168h",
        action="store_true",
        help="Run both default 72h and extended 168h (7-day) lookback evaluations + failure diagnostics",
    )
    parser.add_argument(
        "--check-campaign",
        action="store_true",
        help="Run investigate_campaign() across evaluated suspect anchors to detect cross-suspect shared origins",
    )
    args = parser.parse_args(argv)

    if not args.synthetic_ibm_format and args.trans_csv is None:
        parser.error("Specify --synthetic-ibm-format OR --trans-csv <path>.")

    if args.synthetic_ibm_format:
        sn_thresh = args.supernode_threshold if args.supernode_threshold is not None else 200
        with tempfile.TemporaryDirectory(prefix="headwater_ibm_eval_") as tmp_str:
            tmp_dir = Path(tmp_str)
            csv_path, patterns_path = generate_synthetic_ibm_dataset(tmp_dir)
            db_path = tmp_dir / "ibm_aml.sqlite"
            repo, stats, _ = parse_ibm_csv_to_sqlite(
                csv_path,
                db_path,
                supernode_in_degree_threshold=sn_thresh,
                rebuild_db=True,
            )
            with repo:
                patterns = parse_ibm_patterns(patterns_path)
                if args.max_patterns:
                    patterns = _deterministic_sample(patterns, args.max_patterns)
                summary, _fm, _cfgs = evaluate_patterns(repo, patterns, lookback_hours=72)

            print_evaluation_report(
                summary,
                dataset_label="Synthetic IBM AML (HI-Small Format, 40 Patterns)",
                total_edges=int(stats["total_rows"]),
                lookback_hours=72,
                build_info=f"Ingested in {stats['total_build_sec']}s ({stats['db_size_mb']} MB)",
            )
            overall = summary["OVERALL"]
            if overall["recall_5"] < 0.80 or overall["mrr"] < 0.70:
                print("ERROR: Synthetic evaluation metrics below quality threshold.")
                return 1
            return 0

    # Real IBM AML dataset mode (full 5.08M-row scale)
    sn_thresh = args.supernode_threshold if args.supernode_threshold is not None else 500
    repo, stats, laundering_edges = parse_ibm_csv_to_sqlite(
        args.trans_csv,
        args.db,
        supernode_in_degree_threshold=sn_thresh,
        rebuild_db=args.rebuild_db,
    )

    print("=" * 100)
    print("REAL IBM AML SQLITE INGESTION SUMMARY (ZERO DATA LEAKAGE: Is Laundering EXCLUDED FROM DB)")
    print("=" * 100)
    cache_tag = "REUSED CACHE" if stats.get("reused_cache") else "FRESH BUILD"
    print(
        f"DB: {args.db} ({stats['db_size_mb']} MB) [{cache_tag}] | "
        f"Rows: {stats['total_rows']:,} | Accounts: {stats['unique_accounts']:,} | "
        f"Supernodes (in_deg_7d>={stats['supernode_threshold']}): {stats['supernode_count']:,}"
    )
    print(
        f"Build Timings: load={stats['load_sec']}s | rel+profiles={stats['agg_sec']}s | "
        f"indexes+ANALYZE={stats['index_sec']}s | total={stats['total_build_sec']}s"
    )
    print("Currency Normalization: All 15 currencies converted to unified USD cents via static FX table.")
    print(f"Currencies: {stats['currencies']}")
    print(f"Payment Formats: {stats['payment_formats']}")
    print("=" * 100)
    print()

    with repo:
        if args.patterns_txt is not None:
            patterns = parse_ibm_patterns(args.patterns_txt)
        else:
            patterns, ext_stats = extract_ground_truth_from_laundering_edges(laundering_edges)
            print("=" * 100)
            print("GROUND-TRUTH MULTI-HOP LAUNDERING COMPONENT EXTRACTION (FROM Is Laundering == 1)")
            print("=" * 100)
            print(
                f"Laundering Edges: {ext_stats['total_laundering_edges']:,} "
                f"(non-self: {ext_stats['non_self_edges']:,}) | "
                f"Total Weakly-Connected Components: {ext_stats['total_components']:,}"
            )
            print(
                f"Multi-Hop Components (>=2 edges, >=2 accounts): {ext_stats['multi_hop_components']:,} "
                f"(skipped single-edge: {ext_stats['skipped_single_edge_components']:,})"
            )
            print(f"Typology Counts:  {ext_stats['typology_counts']}")
            print(f"Hop Distribution: {ext_stats['hop_distribution']}")
            print(
                f"Time Span (hours): median={ext_stats['median_duration_h']}h | "
                f"p90={ext_stats['p90_duration_h']}h | max={ext_stats['max_duration_h']}h"
            )
            print("=" * 100)
            print()

        sample_cap = args.max_patterns if args.max_patterns is not None else 200
        evaluated_patterns = _deterministic_sample(patterns, sample_cap) if sample_cap > 0 else patterns
        sample_label = (
            f"IBM HI-Small ({len(evaluated_patterns)}/{len(patterns)} multi-hop cases)"
            if len(evaluated_patterns) < len(patterns)
            else f"IBM HI-Small (ALL {len(patterns)} multi-hop cases)"
        )
        build_info = f"DB={stats['db_size_mb']} MB | Supernodes={stats['supernode_count']:,}"

        # 1. Default 72h evaluation + Failure-Mode Diagnostics
        summary_72, failure_modes_72, cfgs_72 = evaluate_patterns(
            repo,
            evaluated_patterns,
            lookback_hours=72,
            diagnose_failures=True,
        )
        print_evaluation_report(
            summary_72,
            dataset_label=sample_label,
            total_edges=int(stats["total_rows"]),
            lookback_hours=72,
            build_info=build_info,
        )
        print_failure_modes(failure_modes_72, len(evaluated_patterns))

        # 2. Optional 168h (7-day) lookback comparison
        if args.compare_168h:
            print()
            summary_168, failure_modes_168, _ = evaluate_patterns(
                repo,
                evaluated_patterns,
                lookback_hours=168,
                diagnose_failures=True,
            )
            print_evaluation_report(
                summary_168,
                dataset_label=sample_label,
                total_edges=int(stats["total_rows"]),
                lookback_hours=168,
                build_info=build_info,
            )
            print_failure_modes(failure_modes_168, len(evaluated_patterns))

        # 3. Optional multi-suspect campaign verification on real IBM data
        if args.check_campaign and cfgs_72:
            print()
            campaign = investigate_campaign(repo, cfgs_72, min_shared_suspects=2)
            print("=" * 100)
            print("MULTI-SUSPECT CAMPAIGN FUSION CHECK ON REAL IBM HI-SMALL ANCHORS")
            print("=" * 100)
            print(
                f"Suspect Anchors Fused: {campaign.campaign_metrics.suspects_investigated} | "
                f"Elapsed: {campaign.campaign_metrics.total_elapsed_ms:.1f} ms | "
                f"Unique Nodes: {campaign.campaign_metrics.total_unique_nodes:,} | "
                f"Unique Edges: {campaign.campaign_metrics.total_unique_edges:,}"
            )
            print(
                f"Shared Origins (>=2 suspects): {len(campaign.shared_origins)} | "
                f"Shared Relay Mules (>=2 suspects): {len(campaign.shared_relays)}"
            )
            for so in campaign.shared_origins[:5]:
                print(
                    f"  * Shared Origin {so.origin_hash} ({so.origin_bank_id}) -> "
                    f"{so.suspect_count} suspects | traced=${so.indicative_volume_paise / 100:,.2f} | "
                    f"conserved=${so.combined_attributed_paise / 100:,.2f} | "
                    f"mean_conf={so.mean_confidence:.4f}"
                )
            for sr in campaign.shared_relays[:5]:
                print(
                    f"  * Shared Relay  {sr.relay_hash} -> {sr.suspect_count} suspects | "
                    f"pass_through=${sr.total_pass_through_paise / 100:,.2f} | "
                    f"mean_conf={sr.mean_confidence:.4f}"
                )
            print("=" * 100)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
