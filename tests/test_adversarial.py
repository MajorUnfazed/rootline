"""Adversarial red-team test suite targeting evasion, flooding, and convergence edge cases."""

from __future__ import annotations

import json
import random
import tempfile
import threading
import time
from pathlib import Path

from graph_engine import (
    GraphRepository,
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    SQLiteGraphRepository,
    TransactionEdge,
    investigate,
)
from tests.fixtures import (
    ANCHOR_TIME_MS,
    MS_DAY,
    MS_HOUR,
    MS_MIN,
    OPAQUE_BLOB,
    _add_cold_edge,
    _add_recurring_edge,
)


def test_warmup_evasion_volume_spike_caught() -> None:
    """Scammer warms up a relationship with 6x ₹10 over 60d, then blasts ₹2,00,000.

    The warm-up defense must override the familiarity discount (cold_edge_score >= 0.85),
    flag VOLUME_ANOMALY, and outrank a benign recurring transfer of similar amount.
    """
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    blast_amount = 20_000_000  # ₹2,00,000

    with repo:
        # Mule hop into suspect H
        _add_cold_edge(
            repo,
            utr_id="UTR_MULE_TO_H",
            from_hash="mule_b",
            to_hash="acc_h",
            amount_paise=19_800_000,
            timestamp_ms=t - 2 * MS_MIN,
            channel="IMPS",
            origin_bank_id="BANK_B",
        )

        # Warmed-up evasion edge: 6 prior transfers of ₹10 (1,000 paise) over 60 days,
        # now blasting ₹2,00,000 (20,000x spike!) into mule_b.
        repo.insert_transaction(
            TransactionEdge(
                utr_id="UTR_WARMUP_BLAST",
                from_hash="scammer_origin",
                to_hash="mule_b",
                amount_paise=blast_amount,
                timestamp_ms=t - 5 * MS_MIN,
                channel="IMPS",
                origin_bank_id="BANK_A",
                encrypted_provenance=OPAQUE_BLOB,
            )
        )
        repo.upsert_relationship(
            RelationshipEdge(
                from_hash="scammer_origin",
                to_hash="mule_b",
                tx_count=6,
                first_seen_ms=t - 60 * MS_DAY,
                last_seen_ms=t - 2 * MS_DAY,
                total_volume_paise=6_000,  # 6 * ₹10 = ₹60 total
            )
        )

        # Competing benign recurring transfer into mule_b of identical amount (no spike)
        _add_recurring_edge(
            repo,
            utr_id="UTR_BENIGN_RECURRING",
            from_hash="benign_partner",
            to_hash="mule_b",
            amount_paise=blast_amount,
            timestamp_ms=t - 4 * MS_MIN,
            tx_count=8,
            age_days=90,
            channel="IMPS",
            origin_bank_id="BANK_C",
        )

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=19_800_000,
                max_depth=4,
            ),
        )

    assert len(res.paths) == 2
    top = res.paths[0]
    benign = res.paths[1]

    assert [e.utr_id for e in top.edges] == ["UTR_WARMUP_BLAST", "UTR_MULE_TO_H"]
    assert "VOLUME_ANOMALY" in top.flags
    assert top.edges[0].score_breakdown.cold_edge >= 0.85

    assert [e.utr_id for e in benign.edges] == ["UTR_BENIGN_RECURRING", "UTR_MULE_TO_H"]
    assert "VOLUME_ANOMALY" not in benign.flags
    assert benign.edges[0].score_breakdown.cold_edge <= 0.25
    assert top.confidence > benign.confidence + 0.15


def test_normal_recurring_high_value_not_volume_anomaly() -> None:
    """Employer paying ₹50,000 six times over 6 months then ₹55,000 must NOT trigger VOLUME_ANOMALY."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        repo.insert_transaction(
            TransactionEdge(
                utr_id="UTR_SALARY_RAISE",
                from_hash="employer_inc",
                to_hash="acc_h",
                amount_paise=5_500_000,  # ₹55,000
                timestamp_ms=t - 10 * MS_MIN,
                channel="NEFT",
                origin_bank_id="BANK_CORP",
                encrypted_provenance=OPAQUE_BLOB,
            )
        )
        repo.upsert_relationship(
            RelationshipEdge(
                from_hash="employer_inc",
                to_hash="acc_h",
                tx_count=6,
                first_seen_ms=t - 180 * MS_DAY,
                last_seen_ms=t - 30 * MS_DAY,
                total_volume_paise=30_000_000,  # 6 * ₹50,000
            )
        )

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=5_500_000,
                max_depth=3,
            ),
        )

    assert len(res.paths) == 1
    salary_path = res.paths[0]
    assert "VOLUME_ANOMALY" not in salary_path.flags
    assert salary_path.edges[0].score_breakdown.cold_edge <= 0.25


def test_scatter_gather_diamond_convergence() -> None:
    """Origin A -> {B1, B2, B3, B4} -> H consolidates into ConvergentOrigin at index 0."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    anchor_amount = 9_920_000  # 4 * ₹24,800

    with repo:
        for i in range(1, 5):
            relay = f"relay_b{i}"
            # Scatter leg: Origin A -> Bi (₹25,000)
            _add_cold_edge(
                repo,
                utr_id=f"UTR_SCATTER_{i}",
                from_hash="origin_a",
                to_hash=relay,
                amount_paise=2_500_000,
                timestamp_ms=t - (16 + i) * MS_MIN,
                channel="IMPS",
                origin_bank_id="BANK_ORIGIN",
            )
            # Gather leg: Bi -> H (₹24,800) within 20 minutes
            _add_cold_edge(
                repo,
                utr_id=f"UTR_GATHER_{i}",
                from_hash=relay,
                to_hash="acc_h",
                amount_paise=2_480_000,
                timestamp_ms=t - (2 + i * 2) * MS_MIN,
                channel="IMPS",
                origin_bank_id=f"BANK_R{i}",
            )

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=anchor_amount,
                max_depth=4,
            ),
        )

    assert len(res.convergent_origins) >= 1
    co = res.convergent_origins[0]
    assert co.origin_hash == "origin_a"
    assert co.origin_bank_id == "BANK_ORIGIN"
    assert set(co.distinct_intermediaries) == {"relay_b1", "relay_b2", "relay_b3", "relay_b4"}
    assert len(co.path_ids) == 4
    assert co.total_attributed_paise == 9_920_000
    assert co.attribution_ratio >= 0.90
    assert co.combined_confidence > 0.90

    contributing = [p for p in res.paths if p.path_id in co.path_ids]
    assert len(contributing) == 4
    for path in contributing:
        assert "CONVERGENT_ORIGIN" in path.flags
        assert "SPLIT_RECOMBINE" in path.flags

    # Verify JSON serialization of convergent_origins
    serialized = json.loads(json.dumps(res.to_dict()))
    assert serialized["convergent_origins"][0]["origin_hash"] == "origin_a"
    assert len(serialized["convergent_origins"][0]["distinct_intermediaries"]) == 4


def test_fee_skimming_cascade_5_hops() -> None:
    """5-hop mule chain skimming 5% per hop (~19% cumulative shrinkage) still ranks #1."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    # ₹1,00,000 -> ₹95,000 -> ₹90,250 -> ₹85,737 -> ₹81,450 -> H
    hops = [
        ("UTR_SKIM_1", "origin_0", "mule_1", 10_000_000, t - 25 * MS_MIN, "BANK_1"),
        ("UTR_SKIM_2", "mule_1", "mule_2", 9_500_000, t - 20 * MS_MIN, "BANK_2"),
        ("UTR_SKIM_3", "mule_2", "mule_3", 9_025_000, t - 15 * MS_MIN, "BANK_3"),
        ("UTR_SKIM_4", "mule_3", "mule_4", 8_573_700, t - 10 * MS_MIN, "BANK_4"),
        ("UTR_SKIM_5", "mule_4", "acc_h", 8_145_000, t - 5 * MS_MIN, "BANK_5"),
    ]
    with repo:
        for utr, src, dst, amt, ts, bank in hops:
            _add_cold_edge(
                repo,
                utr_id=utr,
                from_hash=src,
                to_hash=dst,
                amount_paise=amt,
                timestamp_ms=ts,
                channel="IMPS",
                origin_bank_id=bank,
            )

        # Distractor noise edges on suspect H and mule_4
        _add_recurring_edge(
            repo,
            utr_id="UTR_SKIM_NOISE",
            from_hash="friend_distractor",
            to_hash="acc_h",
            amount_paise=8_145_000,
            timestamp_ms=t - 12 * MS_HOUR,
            tx_count=10,
            age_days=120,
        )

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=8_145_000,
                max_depth=5,
            ),
        )

    assert len(res.paths) >= 1
    top = res.paths[0]
    assert [e.utr_id for e in top.edges] == [
        "UTR_SKIM_1",
        "UTR_SKIM_2",
        "UTR_SKIM_3",
        "UTR_SKIM_4",
        "UTR_SKIM_5",
    ]
    assert top.confidence > 0.85
    assert "COLD_CHAIN" in top.flags


def test_sub_supernode_flooding_latency_guard() -> None:
    """Non-supernode receiving 450 cold edges in 2h + 4-leg split finishes < 150ms & recovers chain."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    rng = random.Random(1337)
    target_total = 10_000_000  # ₹1,00,000

    with repo:
        repo.upsert_node_profile(
            NodeProfile(
                account_hash="acc_h",
                bank_id="BANK_H",
                in_degree_7d=454,
                out_degree_7d=5,
                is_supernode=False,
                status="WATCHLIST",
            )
        )

        # 450 distinct cold flood edges within the 2-hour window (varying small-to-medium noise)
        flood_edges = [
            TransactionEdge(
                utr_id=f"UTR_FLOOD_{i:04d}",
                from_hash=f"flooder_{i:04d}",
                to_hash="acc_h",
                amount_paise=rng.randint(250_000, 1_100_000),  # ₹2.5k - ₹11k noise
                timestamp_ms=t - rng.randint(1 * MS_MIN, 115 * MS_MIN),
                channel="UPI",
                origin_bank_id="BANK_F",
                encrypted_provenance=OPAQUE_BLOB,
            )
            for i in range(450)
        ]
        repo.insert_transactions(flood_edges)

        # Valid 4-leg split-recombine chain (4 * ₹25,000 = ₹1,00,000) with upstream origins
        for i in range(1, 5):
            _add_cold_edge(
                repo,
                utr_id=f"UTR_TRUE_UP_{i}",
                from_hash=f"true_origin_{i}",
                to_hash=f"true_mule_{i}",
                amount_paise=2_520_000,
                timestamp_ms=t - (18 + i) * MS_MIN,
                channel="IMPS",
                origin_bank_id="BANK_TRUE",
            )
            _add_cold_edge(
                repo,
                utr_id=f"UTR_TRUE_LEG_{i}",
                from_hash=f"true_mule_{i}",
                to_hash="acc_h",
                amount_paise=2_500_000,
                timestamp_ms=t - (4 + i) * MS_MIN,
                channel="IMPS",
                origin_bank_id="BANK_TRUE",
            )

        t0 = time.perf_counter()
        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=target_total,
                max_depth=3,
            ),
        )
        wall_ms = (time.perf_counter() - t0) * 1000.0

    assert wall_ms < 150.0, f"Sub-supernode flood took {wall_ms:.2f} ms (limit 150 ms)"
    assert res.metrics.elapsed_ms < 150.0

    split_paths = [p for p in res.paths if "SPLIT_RECOMBINE" in p.flags]
    assert len(split_paths) == 4
    recovered_origins = {p.edges[0].from_hash for p in split_paths}
    assert recovered_origins == {
        "true_origin_1",
        "true_origin_2",
        "true_origin_3",
        "true_origin_4",
    }


def test_sleeper_mule_lookback_boundary() -> None:
    """Funds parked for 71h 55m are caught under default 72h; 73h 00m requires 96h window."""
    t = ANCHOR_TIME_MS

    # Case 1: 71h 55m idle in middleman B -> caught by default 72h lookback
    repo_inside = SQLiteGraphRepository(":memory:")
    with repo_inside:
        _add_cold_edge(
            repo_inside,
            utr_id="UTR_SLEEP_OUT_1",
            from_hash="acc_b",
            to_hash="acc_h",
            amount_paise=5_000_000,
            timestamp_ms=t,
        )
        _add_cold_edge(
            repo_inside,
            utr_id="UTR_SLEEP_IN_1",
            from_hash="origin_sleeper",
            to_hash="acc_b",
            amount_paise=5_000_000,
            timestamp_ms=t - (71 * MS_HOUR + 55 * MS_MIN),
        )
        res_inside = investigate(
            repo_inside,
            InvestigationConfig("acc_h", t, 5_000_000),
        )

    assert [e.utr_id for e in res_inside.paths[0].edges] == [
        "UTR_SLEEP_IN_1",
        "UTR_SLEEP_OUT_1",
    ]

    # Case 2: 73h 00m idle -> missed under default 72h, recovered when widened to 96h
    repo_outside = SQLiteGraphRepository(":memory:")
    with repo_outside:
        _add_cold_edge(
            repo_outside,
            utr_id="UTR_SLEEP_OUT_2",
            from_hash="acc_b",
            to_hash="acc_h",
            amount_paise=5_000_000,
            timestamp_ms=t,
        )
        _add_cold_edge(
            repo_outside,
            utr_id="UTR_SLEEP_IN_2",
            from_hash="origin_sleeper",
            to_hash="acc_b",
            amount_paise=5_000_000,
            timestamp_ms=t - 73 * MS_HOUR,
        )
        res_72h = investigate(
            repo_outside,
            InvestigationConfig("acc_h", t, 5_000_000, lookback_window_ms=72 * MS_HOUR),
        )
        res_96h = investigate(
            repo_outside,
            InvestigationConfig("acc_h", t, 5_000_000, lookback_window_ms=96 * MS_HOUR),
        )

    assert [e.utr_id for e in res_72h.paths[0].edges] == ["UTR_SLEEP_OUT_2"]
    assert [e.utr_id for e in res_96h.paths[0].edges] == [
        "UTR_SLEEP_IN_2",
        "UTR_SLEEP_OUT_2",
    ]


def test_batch_repository_parity_and_threading_flag() -> None:
    """Batch lookups handle > 500 keys with exact parity to single lookups, and
    check_same_thread=False supports safe cross-thread queries for FastAPI."""
    with tempfile.TemporaryDirectory(prefix="headwater_batch_test_") as tmp_dir:
        db_path = Path(tmp_dir) / "parity.sqlite"
        repo = SQLiteGraphRepository(db_path, check_same_thread=False)

        with repo:
            # Seed 550 node profiles and 550 relationships (exceeds 400-param chunk size)
            profiles = [
                NodeProfile(
                    account_hash=f"acct_{i:04d}",
                    bank_id=f"BANK_{i % 5}",
                    in_degree_7d=i % 50,
                    out_degree_7d=i % 20,
                    is_supernode=(i % 100 == 0),
                    status="WATCHLIST" if i % 7 == 0 else "CLEAN",
                )
                for i in range(550)
            ]
            repo.upsert_node_profiles(profiles)

            rels_same_to = [
                RelationshipEdge(
                    from_hash=f"acct_{i:04d}",
                    to_hash="hub_target",
                    tx_count=(i % 10) + 1,
                    first_seen_ms=ANCHOR_TIME_MS - (i + 1) * MS_HOUR,
                    last_seen_ms=ANCHOR_TIME_MS,
                    total_volume_paise=100_000 * ((i % 10) + 1),
                )
                for i in range(300)
            ]
            rels_multi_to = [
                RelationshipEdge(
                    from_hash=f"acct_{i:04d}",
                    to_hash=f"dst_{i % 25:02d}",
                    tx_count=(i % 8) + 1,
                    first_seen_ms=ANCHOR_TIME_MS - (i + 5) * MS_HOUR,
                    last_seen_ms=ANCHOR_TIME_MS,
                    total_volume_paise=250_000 * ((i % 8) + 1),
                )
                for i in range(300)
            ]
            repo.upsert_relationships(rels_same_to + rels_multi_to)

            # 1. Verify get_node_profiles_batch parity (> 500 keys including missing keys)
            query_hashes = [f"acct_{i:04d}" for i in range(550)] + ["missing_a", "missing_b"]
            batch_profiles = repo.get_node_profiles_batch(query_hashes)
            assert len(batch_profiles) == 550
            for h in query_hashes:
                assert batch_profiles.get(h) == repo.get_node_profile(h)

            # 2. Verify get_relationships_batch parity for both single-to and multi-to (> 500 pairs)
            query_pairs = (
                [(r.from_hash, r.to_hash) for r in rels_same_to]
                + [(r.from_hash, r.to_hash) for r in rels_multi_to]
                + [("acct_0001", "nonexistent_dst")]
            )
            batch_rels = repo.get_relationships_batch(query_pairs)
            assert len(batch_rels) == 600
            for pair in query_pairs:
                assert batch_rels.get(pair) == repo.get_relationship(pair[0], pair[1])

            # Also verify pure single-to batch path (> 250 pairs to same destination)
            same_to_pairs = [(r.from_hash, r.to_hash) for r in rels_same_to]
            batch_same_to = repo.get_relationships_batch(same_to_pairs)
            assert len(batch_same_to) == 300
            for pair in same_to_pairs:
                assert batch_same_to[pair] == repo.get_relationship(pair[0], pair[1])

            # 3. Verify cross-thread access with check_same_thread=False
            thread_errors: list[Exception] = []
            thread_counts: list[int] = []

            def _worker() -> None:
                try:
                    found = repo.get_node_profiles_batch(["acct_0000", "acct_0100", "acct_0200"])
                    thread_counts.append(len(found))
                except Exception as exc:  # pragma: no cover
                    thread_errors.append(exc)

            worker_thread = threading.Thread(target=_worker)
            worker_thread.start()
            worker_thread.join(timeout=5.0)
            assert not thread_errors, f"Cross-thread SQLite access failed: {thread_errors}"
            assert thread_counts == [3]


def test_minimal_four_method_protocol_fallback() -> None:
    """External GraphRepository implementations without batch methods still work seamlessly."""

    class MinimalRepo:
        """Implements ONLY the 4 original GraphRepository Protocol methods."""

        def __init__(self, inner: SQLiteGraphRepository) -> None:
            self._inner = inner

        def get_incoming_edges(
            self,
            to_hash: str,
            start_time_ms: int,
            end_time_ms: int,
            limit: int | None = None,
        ) -> list[TransactionEdge]:
            return self._inner.get_incoming_edges(to_hash, start_time_ms, end_time_ms, limit)

        def get_outgoing_edges(
            self,
            from_hash: str,
            start_time_ms: int,
            end_time_ms: int,
            limit: int | None = None,
        ) -> list[TransactionEdge]:
            return self._inner.get_outgoing_edges(from_hash, start_time_ms, end_time_ms, limit)

        def get_relationship(self, from_hash: str, to_hash: str) -> RelationshipEdge | None:
            return self._inner.get_relationship(from_hash, to_hash)

        def get_node_profile(self, account_hash: str) -> NodeProfile | None:
            return self._inner.get_node_profile(account_hash)

    sqlite_repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    with sqlite_repo:
        _add_cold_edge(sqlite_repo, utr_id="U1", from_hash="a", to_hash="b", amount_paise=1_000_000, timestamp_ms=t - 5 * MS_MIN)
        _add_cold_edge(sqlite_repo, utr_id="U2", from_hash="b", to_hash="h", amount_paise=1_000_000, timestamp_ms=t - 1 * MS_MIN)

        minimal = MinimalRepo(sqlite_repo)
        assert isinstance(minimal, GraphRepository)
        assert not hasattr(minimal, "get_node_profiles_batch")
        assert not hasattr(minimal, "get_relationships_batch")

        res = investigate(minimal, InvestigationConfig("h", t, 1_000_000))

    assert len(res.paths) == 1
    assert [e.utr_id for e in res.paths[0].edges] == ["U1", "U2"]
    assert res.paths[0].confidence > 0.90


def test_weak_hop_cutoff_stops_at_true_origin() -> None:
    """Cold 2-hop chain Origin -> B -> H where Origin has an unrelated 40-day recurring
    salary inflow stops cleanly at Origin at rank #1 without over-expanding to the employer."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        # Cold 2-hop laundering chain: origin_launderer -> mule_b -> suspect_h
        _add_cold_edge(
            repo,
            utr_id="UTR_LAUND_1",
            from_hash="origin_launderer",
            to_hash="mule_b",
            amount_paise=5_050_000,
            timestamp_ms=t - 8 * MS_MIN,
            channel="IMPS",
            origin_bank_id="BANK_A",
        )
        _add_cold_edge(
            repo,
            utr_id="UTR_LAUND_2",
            from_hash="mule_b",
            to_hash="suspect_h",
            amount_paise=5_000_000,
            timestamp_ms=t - 2 * MS_MIN,
            channel="IMPS",
            origin_bank_id="BANK_B",
        )
        # Unrelated 40-day recurring salary into origin_launderer 36 hours prior (hop_score < 0.40)
        _add_recurring_edge(
            repo,
            utr_id="UTR_OLD_SALARY",
            from_hash="employer_corp",
            to_hash="origin_launderer",
            amount_paise=4_800_000,
            timestamp_ms=t - 36 * MS_HOUR,
            tx_count=10,
            age_days=40,
            channel="NEFT",
            origin_bank_id="BANK_CORP",
        )

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="suspect_h",
                anchor_time_ms=t,
                anchor_amount_paise=5_000_000,
                max_depth=5,
            ),
        )

    assert len(res.paths) == 1
    top = res.paths[0]
    assert [e.utr_id for e in top.edges] == ["UTR_LAUND_1", "UTR_LAUND_2"]
    assert top.edges[0].from_hash == "origin_launderer"
    assert top.confidence > 0.90
    assert all(e.from_hash != "employer_corp" for p in res.paths for e in p.edges)


def test_per_node_beam_diversity_prevents_chatty_starvation() -> None:
    """One chatty intermediate account generating 30 branches cannot evict a separate
    high-signal branch from the beam under max_states_per_node=5."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        # Branch 1 (chatty_b): slightly higher depth-1 score, fans out into 30 medium branches
        _add_cold_edge(
            repo,
            utr_id="UTR_CHATTY_H",
            from_hash="chatty_b",
            to_hash="suspect_h",
            amount_paise=10_000_000,
            timestamp_ms=t - 1 * MS_MIN,
        )
        for i in range(30):
            # Each chatty branch terminates at depth 2 with solid ~0.85 confidence
            _add_cold_edge(
                repo,
                utr_id=f"UTR_CHATTY_UP_{i:02d}",
                from_hash=f"chatty_src_{i:02d}",
                to_hash="chatty_b",
                amount_paise=9_500_000 - i * 10_000,
                timestamp_ms=t - (5 + i) * MS_MIN,
            )

        # Branch 2 (clean_c -> deep_relay -> true_origin): slightly delayed hop at depth 2
        # (so depth-2 score is slightly below the 30 chatty branches) followed by a tight hop.
        _add_cold_edge(
            repo,
            utr_id="UTR_CLEAN_H",
            from_hash="clean_c",
            to_hash="suspect_h",
            amount_paise=10_000_000,
            timestamp_ms=t - 2 * MS_MIN,
        )
        _add_cold_edge(
            repo,
            utr_id="UTR_CLEAN_MID",
            from_hash="deep_relay",
            to_hash="clean_c",
            amount_paise=9_900_000,
            timestamp_ms=t - 90 * MS_MIN,  # 90m delay -> depth-2 conf below chatty_b's 30 branches
        )
        _add_cold_edge(
            repo,
            utr_id="UTR_TRUE_ORIGIN",
            from_hash="true_origin",
            to_hash="deep_relay",
            amount_paise=9_950_000,
            timestamp_ms=t - 92 * MS_MIN,
        )

        # With beam_width=10 and max_states_per_node=5, chatty_b can claim at most 5 slots
        # at depth 2, preserving clean_c -> deep_relay so true_origin is still recovered!
        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="suspect_h",
                anchor_time_ms=t,
                anchor_amount_paise=10_000_000,
                max_depth=4,
                beam_width=10,
                max_states_per_node=5,
            ),
        )

    recovered_chains = [[e.utr_id for e in p.edges] for p in res.paths]
    assert ["UTR_TRUE_ORIGIN", "UTR_CLEAN_MID", "UTR_CLEAN_H"] in recovered_chains


def test_pure_cycle_starting_at_suspect_emits_cycle_path() -> None:
    """Pure cycle Origin -> B -> C -> Origin (where suspect_hash == Origin) records the cycle
    in cycles_detected and emits the complete traced path with CYCLE_DETECTED."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        _add_cold_edge(repo, utr_id="UTR_PC_1", from_hash="origin_a", to_hash="node_b", amount_paise=4_000_000, timestamp_ms=t - 15 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_PC_2", from_hash="node_b", to_hash="node_c", amount_paise=3_980_000, timestamp_ms=t - 10 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_PC_3", from_hash="node_c", to_hash="origin_a", amount_paise=3_950_000, timestamp_ms=t - 2 * MS_MIN)

        res = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="origin_a",
                anchor_time_ms=t,
                anchor_amount_paise=3_950_000,
                max_depth=5,
            ),
        )

    assert len(res.cycles_detected) == 1
    assert res.cycles_detected[0].cycle_nodes == ("origin_a", "node_b", "node_c", "origin_a")
    assert len(res.paths) == 1
    assert "CYCLE_DETECTED" in res.paths[0].flags
    assert res.paths[0].edges[0].from_hash == "origin_a"
    assert [e.utr_id for e in res.paths[0].edges] == ["UTR_PC_1", "UTR_PC_2", "UTR_PC_3"]
