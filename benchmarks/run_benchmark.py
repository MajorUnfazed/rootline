"""Headwater Temporal Graph Engine Benchmark: Naive Reverse BFS vs Temporal Beam Search.

Seeds a realistic 50,000+ transaction SQLite graph containing:
- Dense background transaction clusters across 4,000+ accounts
- 3 mega-merchant/aggregator supernodes (600+ in-degree each) with cross-cluster inflow
- Realistic background noise on every intermediate account of the mule ring
- A planted 5-hop cold fraud chain (`origin_branch_99 -> mule_1 -> mule_2 -> mule_3 -> mule_4 -> suspect_h`)

Runs both `naive_reverse_bfs()` and `investigate()` against the identical disk-backed
SQLite database and prints a structured comparison table.
"""

from __future__ import annotations

import os
import random
import sys
import tempfile
import time
from pathlib import Path

# Allow running directly as `python benchmarks/run_benchmark.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graph_engine import (  # noqa: E402
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    SQLiteGraphRepository,
    TransactionEdge,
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
OPAQUE_PROVENANCE = b"\xca\xfe\xba\xbe\x00\x11\x22\x33headwater-sealed"


def seed_benchmark_database(
    db_path: Path,
    *,
    seed: int = 42,
) -> tuple[InvestigationConfig, list[str], int]:
    """Populate a deterministic 50,000+ edge SQLite database for benchmarking."""
    rng = random.Random(seed)
    repo = SQLiteGraphRepository(db_path)

    transactions: list[TransactionEdge] = []
    rel_agg: dict[tuple[str, str], list[int]] = {}  # [count, first_ms, last_ms, total_paise]
    profiles: list[NodeProfile] = []

    def add_tx(
        utr_id: str,
        src: str,
        dst: str,
        amount_paise: int,
        ts_ms: int,
        channel: str = "IMPS",
        bank_id: str = "BANK_A",
        *,
        historical_tx_count: int | None = None,
        historical_age_days: int | None = None,
    ) -> None:
        transactions.append(
            TransactionEdge(
                utr_id=utr_id,
                from_hash=src,
                to_hash=dst,
                amount_paise=amount_paise,
                timestamp_ms=ts_ms,
                channel=channel,
                origin_bank_id=bank_id,
                encrypted_provenance=OPAQUE_PROVENANCE,
            )
        )
        key = (src, dst)
        if key not in rel_agg:
            count = historical_tx_count if historical_tx_count is not None else 1
            first_ms = (
                ts_ms - historical_age_days * MS_DAY
                if historical_age_days is not None
                else ts_ms
            )
            rel_agg[key] = [count, first_ms, ts_ms, amount_paise * count]
        else:
            entry = rel_agg[key]
            entry[0] += 1
            if ts_ms < entry[1]:
                entry[1] = ts_ms
            if ts_ms > entry[2]:
                entry[2] = ts_ms
            entry[3] += amount_paise

    utr_seq = 0

    def next_utr(prefix: str = "UTR") -> str:
        nonlocal utr_seq
        utr_seq += 1
        return f"{prefix}_{utr_seq:07d}"

    # 1. Create account pools
    num_accounts = 4_000
    accounts = [f"acc_{i:05d}" for i in range(num_accounts)]
    supernodes = ["supernode_ecom_1", "supernode_paygw_2", "supernode_utility_3"]

    for idx, sn in enumerate(supernodes):
        profiles.append(
            NodeProfile(
                account_hash=sn,
                bank_id=BANKS[idx % len(BANKS)],
                in_degree_7d=750,
                out_degree_7d=400,
                is_supernode=True,
                status="CLEAN",
            )
        )

    # 2. Seed 3 supernodes with 700 incoming edges each (2,100 edges)
    #    plus dense customer-to-customer and supernode-to-customer links so
    #    unpruned BFS explodes immediately when touching any supernode.
    for sn_idx, sn in enumerate(supernodes):
        base_offset = sn_idx * 700
        for j in range(700):
            cust = accounts[(base_offset + j) % num_accounts]
            ts = ANCHOR_TIME_MS - rng.randint(5 * MS_MIN, 48 * MS_HOUR)
            amt = rng.randint(50_000, 1_500_000)
            add_tx(
                next_utr("UTR_SN_IN"),
                cust,
                sn,
                amt,
                ts,
                channel=rng.choice(CHANNELS),
                bank_id=rng.choice(BANKS),
                historical_tx_count=rng.randint(3, 15),
                historical_age_days=rng.randint(40, 250),
            )
            # Connect customers upstream to dense cluster peers & other supernodes
            other_sn = supernodes[(sn_idx + 1) % len(supernodes)]
            if j % 5 == 0:
                add_tx(
                    next_utr("UTR_SN_X"),
                    other_sn,
                    cust,
                    rng.randint(40_000, 800_000),
                    ts - rng.randint(2 * MS_MIN, 6 * MS_HOUR),
                    channel="UPI",
                    bank_id=rng.choice(BANKS),
                    historical_tx_count=6,
                    historical_age_days=90,
                )

    # 3. Seed dense background clusters (~48,000 realistic interbank transactions)
    #    Organized into 20 dense communities of 200 accounts each so random hops
    #    have realistic branching factors (mean degree ~12).
    cluster_size = 200
    num_clusters = num_accounts // cluster_size
    for _ in range(48_000):
        c = rng.randrange(num_clusters)
        start = c * cluster_size
        src = accounts[start + rng.randrange(cluster_size)]
        dst = accounts[start + rng.randrange(cluster_size)]
        if src == dst:
            dst = accounts[start + ((rng.randrange(cluster_size - 1) + 1) % cluster_size)]
        ts = ANCHOR_TIME_MS - rng.randint(1 * MS_MIN, 70 * MS_HOUR)
        amt = rng.randint(20_000, 5_000_000)
        add_tx(
            next_utr("UTR_BG"),
            src,
            dst,
            amt,
            ts,
            channel=rng.choice(CHANNELS),
            bank_id=rng.choice(BANKS),
            historical_tx_count=rng.randint(4, 20),
            historical_age_days=rng.randint(35, 365),
        )

    # 4. Plant the 5-hop cold fraud chain:
    #    origin_branch_99 -> mule_1 -> mule_2 -> mule_3 -> mule_4 -> suspect_h
    fraud_nodes = [
        "origin_branch_99",
        "mule_1",
        "mule_2",
        "mule_3",
        "mule_4",
        "suspect_h",
    ]
    for node in fraud_nodes:
        profiles.append(
            NodeProfile(
                account_hash=node,
                bank_id="BANK_A",
                in_degree_7d=6,
                out_degree_7d=4,
                is_supernode=False,
                status="FLAGGED_MULE" if node == "suspect_h" else "WATCHLIST",
            )
        )

    planted_utrs: list[str] = []
    planted_specs = [
        ("origin_branch_99", "mule_1", 10_200_000, ANCHOR_TIME_MS - 18 * MS_MIN, "BANK_A"),
        ("mule_1", "mule_2", 10_150_000, ANCHOR_TIME_MS - 14 * MS_MIN, "BANK_B"),
        ("mule_2", "mule_3", 10_100_000, ANCHOR_TIME_MS - 10 * MS_MIN, "BANK_C"),
        ("mule_3", "mule_4", 10_050_000, ANCHOR_TIME_MS - 6 * MS_MIN, "BANK_D"),
        ("mule_4", "suspect_h", 10_000_000, ANCHOR_TIME_MS - 2 * MS_MIN, "BANK_E"),
    ]
    for idx, (src, dst, amt, ts, bank) in enumerate(planted_specs, start=1):
        utr = f"UTR_FRAUD_HOP_{idx}"
        planted_utrs.append(utr)
        add_tx(
            utr,
            src,
            dst,
            amt,
            ts,
            channel="IMPS",
            bank_id=bank,
            historical_tx_count=1,
            historical_age_days=0,
        )

    # 5. Attach supernode refunds & noisy background inflows directly onto suspect_h
    #    and intermediate mules so both engines face real branching + supernode traps.
    #    Notice: the supernode refund is timestamped MORE RECENTLY (1 min ago) than
    #    mule_4 -> suspect_h (2 min ago), so FIFO Naive BFS expands supernode_ecom_1 FIRST!
    add_tx(
        next_utr("UTR_TRAP_SN"),
        supernodes[0],
        "suspect_h",
        10_000_000,
        ANCHOR_TIME_MS - 1 * MS_MIN,
        channel="IMPS",
        bank_id="BANK_A",
        historical_tx_count=1,
        historical_age_days=0,
    )
    add_tx(
        next_utr("UTR_TRAP_SN2"),
        supernodes[1],
        "mule_4",
        9_800_000,
        ANCHOR_TIME_MS - 7 * MS_MIN,
        channel="UPI",
        bank_id="BANK_B",
        historical_tx_count=5,
        historical_age_days=90,
    )

    # Background noise inflows onto suspect_h and mules 1..4
    for target_node in fraud_nodes[1:]:
        for k in range(8):
            noise_src = accounts[rng.randrange(num_accounts)]
            add_tx(
                next_utr("UTR_MULE_NOISE"),
                noise_src,
                target_node,
                rng.randint(150_000, 4_000_000),
                ANCHOR_TIME_MS - rng.randint(4 * MS_HOUR, 60 * MS_HOUR),
                channel="UPI",
                bank_id=rng.choice(BANKS),
                historical_tx_count=rng.randint(6, 20),
                historical_age_days=rng.randint(60, 300),
            )

    # Bulk write to SQLite
    repo.insert_transactions(transactions)
    repo.upsert_relationships(
        RelationshipEdge(
            from_hash=k[0],
            to_hash=k[1],
            tx_count=v[0],
            first_seen_ms=v[1],
            last_seen_ms=v[2],
            total_volume_paise=v[3],
        )
        for k, v in rel_agg.items()
    )
    repo.upsert_node_profiles(profiles)
    repo.connection.execute("ANALYZE;")
    repo.close()

    config = InvestigationConfig(
        suspect_hash="suspect_h",
        anchor_time_ms=ANCHOR_TIME_MS,
        anchor_amount_paise=10_000_000,
        max_depth=5,
        beam_width=25,
    )
    return config, planted_utrs, len(transactions)


def run_benchmark() -> int:
    with tempfile.TemporaryDirectory(prefix="headwater_bench_") as tmp_dir:
        db_path = Path(tmp_dir) / "headwater_bench.sqlite"

        t_seed = time.perf_counter()
        config, planted_utrs, total_edges = seed_benchmark_database(db_path)
        seed_ms = (time.perf_counter() - t_seed) * 1000.0
        db_size_mb = os.path.getsize(db_path) / (1024 * 1024)

        with SQLiteGraphRepository(db_path, init_schema=False) as repo:
            # 1. Naive Reverse BFS baseline (unpruned, no supernode cutoffs)
            bfs_result = naive_reverse_bfs(
                repo,
                config,
                max_nodes_expanded=50_000,
                target_chain_utrs=planted_utrs,
            )

            # 2. Temporal Beam Search (Headwater graph_engine)
            beam_result = investigate(repo, config)

        beam_top_utrs = (
            [e.utr_id for e in beam_result.paths[0].edges] if beam_result.paths else []
        )
        beam_recovered = any(
            [e.utr_id for e in p.edges] == planted_utrs for p in beam_result.paths
        )
        beam_top_match = beam_top_utrs == planted_utrs
        bfs_recovered = bfs_result.contains_chain(planted_utrs)
        speedup = (
            bfs_result.elapsed_ms / beam_result.metrics.elapsed_ms
            if beam_result.metrics.elapsed_ms > 0
            else float("inf")
        )

        print("=" * 86)
        print("HEADWATER TEMPORAL GRAPH ENGINE BENCHMARK")
        print("=" * 86)
        print(
            f"Dataset: {total_edges:,} edges | 4,000+ accounts | 3 supernodes (700 in-degree each)"
        )
        print(
            f"SQLite DB: {db_size_mb:.2f} MB (seeded in {seed_ms:.1f} ms) | Planted chain: 5 hops"
        )
        print("-" * 86)
        header = (
            f"{'Engine':<24} | {'elapsed_ms':>10} | {'nodes_exp':>10} | "
            f"{'edges_scan':>11} | {'safety_cap':>10} | {'recovered':>9}"
        )
        print(header)
        print("-" * 86)
        print(
            f"{'Naive Reverse BFS':<24} | {bfs_result.elapsed_ms:>10.2f} | "
            f"{bfs_result.nodes_expanded:>10,} | {bfs_result.edges_scanned:>11,} | "
            f"{str(bfs_result.hit_safety_cap):>10} | {str(bfs_recovered):>9}"
        )
        print(
            f"{'Temporal Beam Search':<24} | {beam_result.metrics.elapsed_ms:>10.2f} | "
            f"{beam_result.metrics.nodes_expanded:>10,} | {beam_result.metrics.edges_scanned:>11,} | "
            f"{'False':>10} | {str(beam_recovered):>9}"
        )
        print("-" * 86)
        top_conf = beam_result.paths[0].confidence if beam_result.paths else 0.0
        print(f"Speedup:                 {speedup:.1f}x faster than Naive BFS")
        print(f"Beam Top Path (#1):      {beam_top_match} (confidence={top_conf:.4f})")
        print(f"Stopped Supernodes:      {beam_result.stopped_supernodes}")
        print(
            f"Latency Target (<50 ms): "
            f"{'PASS' if beam_result.metrics.elapsed_ms < 50.0 else 'FAIL'} "
            f"({beam_result.metrics.elapsed_ms:.2f} ms)"
        )
        print("=" * 86)

        if not beam_recovered or not beam_top_match:
            print("ERROR: Temporal Beam Search did not recover the planted 5-hop fraud chain as P1.")
            return 1
        if beam_result.metrics.elapsed_ms >= 50.0:
            print("ERROR: Temporal Beam Search exceeded 50 ms latency target.")
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(run_benchmark())
