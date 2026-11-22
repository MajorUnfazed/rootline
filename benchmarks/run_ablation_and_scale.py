"""Ablation study, beam-width sensitivity sweep, and 1M-edge sub-linear scaling benchmark.

Prints three publication-ready tables:
1. Ablation Study (50,000-edge disk-backed SQLite DB with 3 supernodes + planted 5-hop chain)
2. Beam Width Sensitivity Sweep (`beam_width` in [5, 10, 25, 50])
3. Sub-Linear Scaling Curve (`10_000`, `50_000`, `250_000`, `1_000_000` edges)
"""

from __future__ import annotations

import os
import random
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

# Allow running directly as `python benchmarks/run_ablation_and_scale.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graph_engine import (  # noqa: E402
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    SQLiteGraphRepository,
    investigate,
    naive_reverse_bfs,
)

ANCHOR_TIME_MS = 1_795_332_000_000
MS_SEC = 1_000
MS_MIN = 60 * MS_SEC
MS_HOUR = 60 * MS_MIN
MS_DAY = 24 * MS_HOUR

CHANNELS = ("UPI", "IMPS", "NEFT")
BANKS = ("BANK_A", "BANK_B", "BANK_C", "BANK_D", "BANK_E", "BANK_F")
OPAQUE_BLOB = sqlite3.Binary(b"\xca\xfe\xba\xbe\x00\x11\x22\x33headwater-sealed")


def _insert_planted_scenario(
    conn: sqlite3.Connection,
    accounts: list[str],
    rng: random.Random,
    utr_start: int,
) -> tuple[InvestigationConfig, list[str], int]:
    """Insert 3 supernodes (700 in-degree each), planted 5-hop cold fraud chain,
    supernode traps, and realistic background noise on the mule ring."""
    tx_rows: list[tuple[object, ...]] = []
    rel_rows: list[tuple[object, ...]] = []
    profile_rows: list[tuple[object, ...]] = []

    utr_seq = utr_start

    def next_utr(prefix: str) -> str:
        nonlocal utr_seq
        utr_seq += 1
        return f"{prefix}_{utr_seq:08d}"

    supernodes = ["supernode_ecom_1", "supernode_paygw_2", "supernode_utility_3"]
    for idx, sn in enumerate(supernodes):
        profile_rows.append((sn, BANKS[idx % len(BANKS)], 750, 400, 1, "CLEAN"))

    num_accounts = len(accounts)
    for sn_idx, sn in enumerate(supernodes):
        base_offset = (sn_idx * 700) % num_accounts
        other_sn = supernodes[(sn_idx + 1) % len(supernodes)]
        for j in range(700):
            cust = accounts[(base_offset + j) % num_accounts]
            ts = ANCHOR_TIME_MS - rng.randint(5 * MS_MIN, 48 * MS_HOUR)
            amt = rng.randint(50_000, 1_500_000)
            tx_rows.append(
                (next_utr("UTR_SN_IN"), cust, sn, amt, ts, CHANNELS[j % 3], BANKS[j % 6], OPAQUE_BLOB)
            )
            rel_rows.append((cust, sn, 6, ts - 90 * MS_DAY, ts, amt * 6))
            if j % 5 == 0:
                ts_x = ts - rng.randint(2 * MS_MIN, 6 * MS_HOUR)
                amt_x = rng.randint(40_000, 800_000)
                tx_rows.append(
                    (next_utr("UTR_SN_X"), other_sn, cust, amt_x, ts_x, "UPI", BANKS[j % 6], OPAQUE_BLOB)
                )
                rel_rows.append((other_sn, cust, 6, ts_x - 90 * MS_DAY, ts_x, amt_x * 6))

    # Planted 5-hop cold fraud chain: origin_branch_99 -> mule_1 -> mule_2 -> mule_3 -> mule_4 -> suspect_h
    fraud_nodes = [
        "origin_branch_99",
        "mule_1",
        "mule_2",
        "mule_3",
        "mule_4",
        "suspect_h",
    ]
    for node in fraud_nodes:
        profile_rows.append(
            (node, "BANK_A", 6, 4, 0, "FLAGGED_MULE" if node == "suspect_h" else "WATCHLIST")
        )

    planted_specs = [
        ("origin_branch_99", "mule_1", 10_200_000, ANCHOR_TIME_MS - 18 * MS_MIN, "BANK_A"),
        ("mule_1", "mule_2", 10_150_000, ANCHOR_TIME_MS - 14 * MS_MIN, "BANK_B"),
        ("mule_2", "mule_3", 10_100_000, ANCHOR_TIME_MS - 10 * MS_MIN, "BANK_C"),
        ("mule_3", "mule_4", 10_050_000, ANCHOR_TIME_MS - 6 * MS_MIN, "BANK_D"),
        ("mule_4", "suspect_h", 10_000_000, ANCHOR_TIME_MS - 2 * MS_MIN, "BANK_E"),
    ]
    planted_utrs: list[str] = []
    for idx, (src, dst, amt, ts, bank) in enumerate(planted_specs, start=1):
        utr = f"UTR_FRAUD_HOP_{idx}"
        planted_utrs.append(utr)
        tx_rows.append((utr, src, dst, amt, ts, "IMPS", bank, OPAQUE_BLOB))
        rel_rows.append((src, dst, 1, ts, ts, amt))

    # Supernode traps directly attached to suspect_h (more recent than mule_4) and mule_4
    ts_trap1 = ANCHOR_TIME_MS - 1 * MS_MIN
    tx_rows.append(
        (next_utr("UTR_TRAP_SN"), supernodes[0], "suspect_h", 10_000_000, ts_trap1, "IMPS", "BANK_A", OPAQUE_BLOB)
    )
    rel_rows.append((supernodes[0], "suspect_h", 1, ts_trap1, ts_trap1, 10_000_000))

    ts_trap2 = ANCHOR_TIME_MS - 7 * MS_MIN
    tx_rows.append(
        (next_utr("UTR_TRAP_SN2"), supernodes[1], "mule_4", 9_800_000, ts_trap2, "UPI", "BANK_B", OPAQUE_BLOB)
    )
    rel_rows.append((supernodes[1], "mule_4", 5, ts_trap2 - 90 * MS_DAY, ts_trap2, 49_000_000))

    # Background noise inflows onto suspect_h and mules 1..4 (spanning both <72h and >72h)
    for target_node in fraud_nodes[1:]:
        for k in range(10):
            noise_src = accounts[rng.randrange(num_accounts)]
            age_window = rng.randint(4 * MS_HOUR, 60 * MS_HOUR) if k < 6 else rng.randint(80 * MS_HOUR, 13 * MS_DAY)
            ts_n = ANCHOR_TIME_MS - age_window
            amt_n = rng.randint(150_000, 4_000_000)
            tx_rows.append(
                (next_utr("UTR_MULE_NOISE"), noise_src, target_node, amt_n, ts_n, "UPI", BANKS[k % 6], OPAQUE_BLOB)
            )
            rel_rows.append((noise_src, target_node, 8, ts_n - 120 * MS_DAY, ts_n, amt_n * 8))

    with conn:
        conn.executemany(
            "INSERT INTO transaction_edges VALUES (?,?,?,?,?,?,?,?)",
            tx_rows,
        )
        conn.executemany(
            "INSERT INTO relationship_edges VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(from_hash, to_hash) DO UPDATE SET "
            "tx_count = excluded.tx_count, first_seen_ms = excluded.first_seen_ms, "
            "last_seen_ms = excluded.last_seen_ms, total_volume_paise = excluded.total_volume_paise",
            rel_rows,
        )
        conn.executemany(
            "INSERT INTO node_profiles VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(account_hash) DO UPDATE SET "
            "bank_id = excluded.bank_id, in_degree_7d = excluded.in_degree_7d, "
            "out_degree_7d = excluded.out_degree_7d, is_supernode = excluded.is_supernode, "
            "status = excluded.status",
            profile_rows,
        )

    config = InvestigationConfig(
        suspect_hash="suspect_h",
        anchor_time_ms=ANCHOR_TIME_MS,
        anchor_amount_paise=10_000_000,
        max_depth=5,
        beam_width=25,
    )
    return config, planted_utrs, utr_seq


def _append_background_edges(
    conn: sqlite3.Connection,
    accounts: list[str],
    count: int,
    rng: random.Random,
    utr_start: int,
    *,
    span_days: int = 14,
    populate_relationships: bool = True,
) -> int:
    """Bulk-insert `count` realistic clustered background transactions into SQLite."""
    num_accounts = len(accounts)
    cluster_size = 200
    num_clusters = max(1, num_accounts // cluster_size)
    max_offset_ms = span_days * MS_DAY
    chunk_size = 50_000
    utr_seq = utr_start

    for chunk_start in range(0, count, chunk_size):
        size = min(chunk_size, count - chunk_start)
        tx_batch: list[tuple[object, ...]] = []
        rel_batch: list[tuple[object, ...]] = []

        for _ in range(size):
            utr_seq += 1
            c = rng.randrange(num_clusters)
            base = c * cluster_size
            i_src = rng.randrange(cluster_size)
            i_dst = rng.randrange(cluster_size)
            if i_src == i_dst:
                i_dst = (i_dst + 1) % cluster_size
            src = accounts[base + i_src]
            dst = accounts[base + i_dst]
            ts = ANCHOR_TIME_MS - rng.randint(1 * MS_MIN, max_offset_ms)
            amt = rng.randint(20_000, 5_000_000)
            ch = CHANNELS[utr_seq % 3]
            bank = BANKS[utr_seq % 6]
            tx_batch.append((f"UTR_BG_{utr_seq:08d}", src, dst, amt, ts, ch, bank, OPAQUE_BLOB))
            if populate_relationships:
                rel_batch.append((src, dst, 6, ts - 90 * MS_DAY, ts, amt * 6))

        with conn:
            conn.executemany(
                "INSERT INTO transaction_edges VALUES (?,?,?,?,?,?,?,?)",
                tx_batch,
            )
            if populate_relationships and rel_batch:
                conn.executemany(
                    "INSERT INTO relationship_edges VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(from_hash, to_hash) DO UPDATE SET "
                    "tx_count = relationship_edges.tx_count + 1, "
                    "first_seen_ms = MIN(relationship_edges.first_seen_ms, excluded.first_seen_ms), "
                    "last_seen_ms = MAX(relationship_edges.last_seen_ms, excluded.last_seen_ms), "
                    "total_volume_paise = relationship_edges.total_volume_paise + excluded.total_volume_paise",
                    rel_batch,
                )

    return utr_seq


def _db_file_size_mb(conn: sqlite3.Connection, db_path: Path) -> float:
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    return os.path.getsize(db_path) / (1024 * 1024)


def run_ablation_and_sweep(tmp_dir: Path) -> None:
    """Run Table 1 (Ablation Study) and Table 2 (Beam Width Sweep) on a 50,000-edge DB."""
    db_path = tmp_dir / "ablation_50k.sqlite"
    rng = random.Random(42)
    accounts = [f"acc_{i:05d}" for i in range(4_000)]

    repo = SQLiteGraphRepository(db_path)
    conn = repo.connection
    conn.execute("PRAGMA synchronous=OFF;")

    config, planted_utrs, utr_seq = _insert_planted_scenario(conn, accounts, rng, utr_start=0)
    current_edges = conn.execute("SELECT COUNT(*) FROM transaction_edges").fetchone()[0]
    remaining_bg = max(0, 50_000 - current_edges)
    _append_background_edges(conn, accounts, remaining_bg, rng, utr_seq, span_days=14)

    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("ANALYZE;")
    total_edges = conn.execute("SELECT COUNT(*) FROM transaction_edges").fetchone()[0]
    db_mb = _db_file_size_mb(conn, db_path)

    # 1. Naive Reverse BFS (unbounded lookback & depth, 50k node cap)
    unbounded_cfg = InvestigationConfig(
        suspect_hash=config.suspect_hash,
        anchor_time_ms=config.anchor_time_ms,
        anchor_amount_paise=config.anchor_amount_paise,
        lookback_window_ms=365 * MS_DAY,
        max_depth=50,
    )
    res_naive = naive_reverse_bfs(
        repo,
        unbounded_cfg,
        max_nodes_expanded=50_000,
        target_chain_utrs=planted_utrs,
    )

    # 2. Index + Depth Cap Only (72h temporal index + depth=5, no beam, no supernode cutoff, 50k cap)
    res_idx_depth = naive_reverse_bfs(
        repo,
        config,
        max_nodes_expanded=50_000,
        target_chain_utrs=planted_utrs,
    )

    # 3. Beam Search Only (beam=25, supernode cutoff disabled)
    beam_only_cfg = InvestigationConfig(
        suspect_hash=config.suspect_hash,
        anchor_time_ms=config.anchor_time_ms,
        anchor_amount_paise=config.anchor_amount_paise,
        max_depth=5,
        beam_width=25,
        enable_supernode_cutoff=False,
    )
    res_beam_only = investigate(repo, beam_only_cfg)

    # 4. Full Engine (Index + Beam=25 + Supernode Cutoff + Batch Lookups)
    res_full = investigate(repo, config)

    def _top1_info(res) -> tuple[bool, float]:
        if not res.paths:
            return False, 0.0
        top_utrs = [e.utr_id for e in res.paths[0].edges]
        return (top_utrs == planted_utrs), res.paths[0].confidence

    beam_only_top1, beam_only_conf = _top1_info(res_beam_only)
    full_top1, full_conf = _top1_info(res_full)

    print("=" * 94)
    print(f"TABLE 1: ABLATION STUDY ({total_edges:,} edges | {db_mb:.2f} MB SQLite | 3 Supernodes | 5-Hop Chain)")
    print("=" * 94)
    print(
        f"{'Configuration':<34} | {'elapsed_ms':>10} | {'nodes_exp':>10} | "
        f"{'edges_scan':>11} | {'rec_top1':>8} | {'top1_conf':>9}"
    )
    print("-" * 94)
    print(
        f"{'1. Naive Reverse BFS (unbounded)':<34} | {res_naive.elapsed_ms:>10.2f} | "
        f"{res_naive.nodes_expanded:>10,} | {res_naive.edges_scanned:>11,} | "
        f"{str(res_naive.contains_chain(planted_utrs)):>8} | {'N/A':>9}"
    )
    print(
        f"{'2. Index + Depth Cap Only':<34} | {res_idx_depth.elapsed_ms:>10.2f} | "
        f"{res_idx_depth.nodes_expanded:>10,} | {res_idx_depth.edges_scanned:>11,} | "
        f"{str(res_idx_depth.contains_chain(planted_utrs)):>8} | {'N/A':>9}"
    )
    print(
        f"{'3. Beam Search Only (no SN cut)':<34} | {res_beam_only.metrics.elapsed_ms:>10.2f} | "
        f"{res_beam_only.metrics.nodes_expanded:>10,} | {res_beam_only.metrics.edges_scanned:>11,} | "
        f"{str(beam_only_top1):>8} | {beam_only_conf:>9.4f}"
    )
    print(
        f"{'4. Full Engine (Beam+SN+Batch)':<34} | {res_full.metrics.elapsed_ms:>10.2f} | "
        f"{res_full.metrics.nodes_expanded:>10,} | {res_full.metrics.edges_scanned:>11,} | "
        f"{str(full_top1):>8} | {full_conf:>9.4f}"
    )
    print("=" * 94)
    print()

    # Table 2: Beam Width Sensitivity Sweep
    print("=" * 84)
    print("TABLE 2: BEAM WIDTH SENSITIVITY SWEEP (50,000-edge DB, Full Engine)")
    print("=" * 84)
    print(
        f"{'beam_width':>10} | {'elapsed_ms':>10} | {'nodes_exp':>10} | "
        f"{'edges_scan':>11} | {'rec_top1':>8} | {'top1_conf':>9}"
    )
    print("-" * 84)
    for bw in (5, 10, 25, 50):
        sweep_cfg = InvestigationConfig(
            suspect_hash=config.suspect_hash,
            anchor_time_ms=config.anchor_time_ms,
            anchor_amount_paise=config.anchor_amount_paise,
            max_depth=5,
            beam_width=bw,
        )
        r = investigate(repo, sweep_cfg)
        rec, conf = _top1_info(r)
        print(
            f"{bw:>10} | {r.metrics.elapsed_ms:>10.2f} | {r.metrics.nodes_expanded:>10,} | "
            f"{r.metrics.edges_scanned:>11,} | {str(rec):>8} | {conf:>9.4f}"
        )
    print("=" * 84)
    print()

    repo.close()


def run_scaling_curve(tmp_dir: Path) -> bool:
    """Run Table 3 (Sub-Linear Scaling Curve) incrementally from 10k up to 1,000,000 edges."""
    db_path = tmp_dir / "scaling_1m.sqlite"
    rng = random.Random(2026)
    # 25,000 accounts across 125 dense communities keeps per-account degree realistic at 1M edges.
    accounts = [f"s_acc_{i:05d}" for i in range(25_000)]

    repo = SQLiteGraphRepository(db_path)
    conn = repo.connection
    conn.execute("PRAGMA cache_size=-128000;")
    conn.execute("PRAGMA synchronous=OFF;")

    config, planted_utrs, utr_seq = _insert_planted_scenario(conn, accounts, rng, utr_start=0)
    current_edges = conn.execute("SELECT COUNT(*) FROM transaction_edges").fetchone()[0]

    targets = (10_000, 50_000, 250_000, 1_000_000)

    print("=" * 94)
    print("TABLE 3: SUB-LINEAR SCALING CURVE (Incremental Disk-Backed SQLite, Planted 5-Hop Chain)")
    print("=" * 94)
    print(
        f"{'edge_count':>12} | {'db_size_mb':>10} | {'elapsed_ms':>10} | "
        f"{'nodes_exp':>10} | {'edges_scan':>11} | {'recovered':>9}"
    )
    print("-" * 94)

    all_passed = True
    for target_edges in targets:
        delta = max(0, target_edges - current_edges)
        if delta > 0:
            conn.execute("PRAGMA synchronous=OFF;")
            utr_seq = _append_background_edges(
                conn,
                accounts,
                delta,
                rng,
                utr_seq,
                span_days=14,
                # Populate relationship rows directly for the first 50k edges; at 250k/1M,
                # skip redundant per-row relationship upserts during bulk append since
                # transaction_edges carries the full 1M indexed ledger & fraud/supernode
                # relationships are already populated.
                populate_relationships=(target_edges <= 50_000),
            )
            current_edges += delta

        conn.execute("PRAGMA synchronous=NORMAL;")
        if target_edges <= 50_000:
            conn.execute("ANALYZE;")
        db_mb = _db_file_size_mb(conn, db_path)

        res = investigate(repo, config)
        recovered = bool(
            res.paths and [e.utr_id for e in res.paths[0].edges] == planted_utrs
        )

        print(
            f"{current_edges:>12,} | {db_mb:>10.2f} | {res.metrics.elapsed_ms:>10.2f} | "
            f"{res.metrics.nodes_expanded:>10,} | {res.metrics.edges_scanned:>11,} | "
            f"{str(recovered):>9}"
        )

        if not recovered or res.metrics.elapsed_ms >= 50.0:
            all_passed = False

    print("=" * 94)
    repo.close()
    return all_passed


def main() -> int:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="headwater_ablation_scale_") as tmp_str:
        tmp_dir = Path(tmp_str)
        run_ablation_and_sweep(tmp_dir)
        scale_ok = run_scaling_curve(tmp_dir)

    total_sec = time.perf_counter() - t0
    print(f"Total benchmark suite runtime: {total_sec:.2f}s | 1M-Edge Target (<50 ms & Recovered): {'PASS' if scale_ok else 'FAIL'}")
    return 0 if scale_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
