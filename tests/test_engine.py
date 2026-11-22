"""Deterministic pytest suite covering core algorithms, edge cases, schema, and contracts."""

from __future__ import annotations

import json

import pytest

from graph_engine import (
    GraphRepository,
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    SQLiteGraphRepository,
    TransactionEdge,
    compute_amount_score,
    compute_cold_edge_score,
    compute_time_score,
    investigate,
    naive_reverse_bfs,
)
from tests.fixtures import (
    ANCHOR_TIME_MS,
    MS_DAY,
    MS_HOUR,
    MS_MIN,
    OPAQUE_BLOB,
    build_cash_break_scenario,
    build_clock_skew_scenario,
    build_commingling_scenario,
    build_four_hop_cold_mule_chain,
    build_friends_vs_cold_funnel,
    build_round_tripping_cycle,
    build_split_and_recombine,
    build_supernode_cutoff_scenario,
)


# ---------------------------------------------------------------------------
# 1. Seven Mandatory Deterministic Scenarios
# ---------------------------------------------------------------------------


def test_four_hop_cold_mule_chain() -> None:
    """4-Hop Cold Mule Chain (Branch 42 -> B -> C -> D -> H) ranks #1 with conf > 0.80."""
    repo, config, expected_utrs = build_four_hop_cold_mule_chain()
    with repo:
        result = investigate(repo, config)

    assert len(result.paths) >= 1
    top = result.paths[0]
    assert top.path_id == "P1"
    assert top.confidence > 0.80
    assert "COLD_CHAIN" in top.flags

    actual_utrs = [edge.utr_id for edge in top.edges]
    assert actual_utrs == expected_utrs

    # Verify intact origin-to-suspect ordering
    assert top.edges[0].from_hash == "branch_42"
    assert top.edges[-1].to_hash == "acc_h"
    for prev_edge, next_edge in zip(top.edges, top.edges[1:]):
        assert prev_edge.to_hash == next_edge.from_hash
        assert prev_edge.provenance_locked is True


def test_normal_friends_splitting_bills_false_positive_suppression() -> None:
    """4 recurring friends sending ₹2,000 each score < 0.45 and far below cold strangers."""
    (friends_repo, friends_cfg), (strangers_repo, strangers_cfg) = (
        build_friends_vs_cold_funnel()
    )

    with friends_repo, strangers_repo:
        friends_result = investigate(friends_repo, friends_cfg)
        strangers_result = investigate(strangers_repo, strangers_cfg)

    assert len(friends_result.paths) == 4
    assert len(strangers_result.paths) == 4

    max_friend_conf = max(p.confidence for p in friends_result.paths)
    min_stranger_conf = min(p.confidence for p in strangers_result.paths)

    assert max_friend_conf < 0.45, f"Expected friend confidence < 0.45, got {max_friend_conf}"
    assert min_stranger_conf > 0.80, (
        f"Expected cold stranger funnel > 0.80, got {min_stranger_conf}"
    )
    assert min_stranger_conf - max_friend_conf > 0.35

    for friend_path in friends_result.paths:
        assert "SPLIT_RECOMBINE" not in friend_path.flags
        assert "COLD_CHAIN" not in friend_path.flags

    for stranger_path in strangers_result.paths:
        assert "SPLIT_RECOMBINE" in stranger_path.flags
        assert "COLD_CHAIN" in stranger_path.flags


def test_split_and_recombine_fan_in_traced_upstream() -> None:
    """₹1,00,000 split into four ₹25,000 cold transfers is detected, flagged, and traced upstream."""
    repo, config = build_split_and_recombine()
    with repo:
        result = investigate(repo, config)

    split_paths = [p for p in result.paths if "SPLIT_RECOMBINE" in p.flags]
    assert len(split_paths) == 4

    traced_sources = set()
    traced_mules = set()
    for path in split_paths:
        assert path.confidence > 0.80
        assert "COLD_CHAIN" in path.flags
        assert len(path.edges) == 2
        src_edge, leg_edge = path.edges
        assert src_edge.to_hash == leg_edge.from_hash
        assert leg_edge.to_hash == "acc_h"
        assert leg_edge.amount_paise == 2_500_000
        assert leg_edge.score_breakdown.amount >= 0.85
        traced_sources.add(src_edge.from_hash)
        traced_mules.add(leg_edge.from_hash)

    assert traced_sources == {"source_1", "source_2", "source_3", "source_4"}
    assert traced_mules == {"mule_1", "mule_2", "mule_3", "mule_4"}

    # Unrelated ₹12k noise edge must NOT be boosted/tagged as SPLIT_RECOMBINE
    noise_paths = [
        p for p in result.paths if any(e.utr_id == "UTR_UNRELATED" for e in p.edges)
    ]
    assert len(noise_paths) == 1
    assert "SPLIT_RECOMBINE" not in noise_paths[0].flags
    assert noise_paths[0].confidence < min(p.confidence for p in split_paths)


def test_round_tripping_cycle_terminates_and_alerts() -> None:
    """Cycle A -> B -> C -> A -> H terminates cleanly and populates cycles_detected."""
    repo, config = build_round_tripping_cycle()
    with repo:
        result = investigate(repo, config)

    assert len(result.cycles_detected) == 1
    cycle = result.cycles_detected[0]
    assert cycle.cycle_nodes == ("acc_a", "acc_b", "acc_c", "acc_a")
    assert set(cycle.utr_ids) == {"UTR_CYC_AB", "UTR_CYC_BC", "UTR_CYC_CA"}
    assert cycle.duration_ms == 10 * MS_MIN

    cycle_paths = [p for p in result.paths if "CYCLE_DETECTED" in p.flags]
    assert len(cycle_paths) >= 1
    assert [e.utr_id for e in cycle_paths[0].edges] == [
        "UTR_CYC_AB",
        "UTR_CYC_BC",
        "UTR_CYC_CA",
        "UTR_CYC_AH",
    ]


def test_clock_skew_recovery_without_infinite_loop() -> None:
    """Upstream transfer timestamped 4s AFTER downstream transfer is recovered safely."""
    repo, config = build_clock_skew_scenario()
    with repo:
        result = investigate(repo, config)

    # Verify UTR_SKEW_AB -> UTR_SKEW_BH is recovered without infinite ping-pong looping
    has_skew_chain = any(
        ["UTR_SKEW_AB", "UTR_SKEW_BH"] == [e.utr_id for e in p.edges[-2:]]
        for p in result.paths
    )
    assert has_skew_chain, f"Clock-skew chain not recovered; paths={result.paths}"
    assert result.metrics.nodes_expanded <= 5
    # Verify time_score treated delta_t = max(0, T - (T+4s)) = 0 -> 1.0
    for path in result.paths:
        for edge in path.edges:
            if edge.utr_id == "UTR_SKEW_AB":
                assert edge.score_breakdown.time == pytest.approx(1.0)


def test_supernode_cutoff_does_not_expand_innocent_customers() -> None:
    """Mega-merchant with 600 incoming edges is halted immediately without scanning them."""
    repo, config = build_supernode_cutoff_scenario()
    with repo:
        result = investigate(repo, config)

    assert result.stopped_supernodes == ["mega_merchant"]
    assert len(result.paths) == 1
    top = result.paths[0]
    assert "SUPERNODE_HALT" in top.flags
    assert [e.utr_id for e in top.edges] == ["UTR_REFUND_MH"]

    # Crucial guarantee: the 600 customer edges into mega_merchant were never fetched
    assert result.metrics.nodes_expanded == 1
    assert result.metrics.edges_scanned == 1
    for path in result.paths:
        for edge in path.edges:
            assert not edge.from_hash.startswith("cust_")


def test_commingling_cold_chain_outranks_recurring_salary() -> None:
    """Cold funds 3m ago decisively outrank 2-day-old recurring salary through middleman B."""
    repo, config = build_commingling_scenario()
    with repo:
        result = investigate(repo, config)

    assert len(result.paths) == 2
    cold_path = result.paths[0]
    salary_path = result.paths[1]

    assert [e.utr_id for e in cold_path.edges] == ["UTR_MIX_COLD", "UTR_MIX_BH"]
    assert [e.utr_id for e in salary_path.edges] == ["UTR_MIX_SALARY", "UTR_MIX_BH"]

    assert cold_path.confidence > 0.85
    assert salary_path.confidence < 0.60
    assert cold_path.confidence - salary_path.confidence > 0.30
    assert "COLD_CHAIN" in cold_path.flags
    assert "COLD_CHAIN" not in salary_path.flags


# ---------------------------------------------------------------------------
# 2. Additional Edge-Case, Contract, Schema & Baseline Tests
# ---------------------------------------------------------------------------


def test_cash_break_endpoint_halts_and_flags() -> None:
    """COUNTER / ATM_OUT channel flags CASH_BREAK and halts further upstream expansion."""
    repo, config = build_cash_break_scenario()
    with repo:
        result = investigate(repo, config)

    assert len(result.paths) == 1
    path = result.paths[0]
    assert "CASH_BREAK" in path.flags
    assert [e.utr_id for e in path.edges] == ["UTR_CASH_DEPOSIT", "UTR_TO_SUSPECT"]
    assert all(e.from_hash != "should_not_be_reached" for e in path.edges)


def test_dust_filter_toggle() -> None:
    """Transfers below 2% of target are ignored unless include_dust=True."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    with repo:
        repo.insert_transaction(
            TransactionEdge(
                utr_id="UTR_DUST",
                from_hash="acc_dust",
                to_hash="acc_h",
                amount_paise=10_000,  # 0.1% of 10,000,000
                timestamp_ms=t - MS_MIN,
                channel="UPI",
                origin_bank_id="BANK_1",
                encrypted_provenance=OPAQUE_BLOB,
            )
        )
        res_filtered = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=10_000_000,
                include_dust=False,
            ),
        )
        res_included = investigate(
            repo,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=10_000_000,
                include_dust=True,
            ),
        )

    assert res_filtered.paths == []
    assert len(res_included.paths) == 1
    assert res_included.paths[0].edges[0].utr_id == "UTR_DUST"


def test_output_json_contract_and_opaque_provenance() -> None:
    """to_dict() produces clean JSON matching Member 3's contract without leaking raw blobs."""
    repo, config, _ = build_four_hop_cold_mule_chain()
    with repo:
        result = investigate(repo, config)

    payload = result.to_dict()
    serialized = json.dumps(payload)
    parsed = json.loads(serialized)

    assert set(parsed.keys()) == {
        "suspect_hash",
        "anchor_time_ms",
        "anchor_amount_paise",
        "paths",
        "cycles_detected",
        "stopped_supernodes",
        "convergent_origins",
        "flow_summary",
        "metrics",
    }
    assert isinstance(parsed["convergent_origins"], list)
    assert isinstance(parsed["flow_summary"], dict)
    assert set(parsed["metrics"].keys()) == {
        "elapsed_ms",
        "nodes_expanded",
        "edges_scanned",
    }

    first_path = parsed["paths"][0]
    assert set(first_path.keys()) == {"path_id", "confidence", "flags", "edges"}
    first_edge = first_path["edges"][0]
    assert set(first_edge.keys()) == {
        "utr_id",
        "from_hash",
        "to_hash",
        "amount_paise",
        "timestamp_ms",
        "channel",
        "origin_bank_id",
        "provenance_locked",
        "hop_score",
        "score_breakdown",
    }
    assert first_edge["provenance_locked"] is True
    assert set(first_edge["score_breakdown"].keys()) == {"time", "amount", "cold_edge"}
    assert "encrypted-branch-tag" not in serialized


def test_sqlite_schema_protocol_and_index_query_plans() -> None:
    """SQLiteGraphRepository conforms to GraphRepository Protocol and uses composite indexes."""
    repo = SQLiteGraphRepository(":memory:")
    with repo:
        assert isinstance(repo, GraphRepository)

        incoming_plan = repo.connection.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT utr_id FROM transaction_edges "
            "WHERE to_hash = ? AND timestamp_ms BETWEEN ? AND ? "
            "ORDER BY timestamp_ms DESC",
            ("acc_h", 0, ANCHOR_TIME_MS),
        ).fetchall()
        incoming_plan_str = " ".join(str(row) for row in incoming_plan)
        assert "idx_tx_to_time" in incoming_plan_str

        outgoing_plan = repo.connection.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT utr_id FROM transaction_edges "
            "WHERE from_hash = ? AND timestamp_ms BETWEEN ? AND ? "
            "ORDER BY timestamp_ms ASC",
            ("acc_a", 0, ANCHOR_TIME_MS),
        ).fetchall()
        outgoing_plan_str = " ".join(str(row) for row in outgoing_plan)
        assert "idx_tx_from_time" in outgoing_plan_str


def test_scoring_monotonicity_and_bounds() -> None:
    """Unit checks on deterministic scoring curves."""
    t = ANCHOR_TIME_MS
    assert compute_time_score(t, t) == pytest.approx(1.0)
    assert compute_time_score(t, t + 5_000) == pytest.approx(1.0)  # clock skew clamped
    assert compute_time_score(t, t - 5 * MS_MIN) > compute_time_score(t, t - 2 * MS_HOUR)
    assert 0.15 <= compute_time_score(t, t - 72 * MS_HOUR) <= 0.16

    assert compute_amount_score(1_000_000, 1_000_000) == pytest.approx(1.0)
    assert compute_amount_score(1_000_000, 950_000) >= 0.95  # 5% fee skim
    assert compute_amount_score(250_000, 1_000_000) < 0.25

    assert compute_cold_edge_score(None, t) == pytest.approx(1.0)
    old_friend = RelationshipEdge("a", "b", tx_count=6, first_seen_ms=t - 45 * MS_DAY, last_seen_ms=t, total_volume_paise=100)
    assert compute_cold_edge_score(old_friend, t) == pytest.approx(0.20)
    same_day_smurf = RelationshipEdge("a", "b", tx_count=4, first_seen_ms=t - 10 * MS_MIN, last_seen_ms=t, total_volume_paise=100)
    assert compute_cold_edge_score(same_day_smurf, t) >= 0.85


def test_naive_reverse_bfs_hits_safety_cap_on_supernode() -> None:
    """Naive BFS ignores supernode cutoffs and hits safety ceiling cleanly."""
    repo, config = build_supernode_cutoff_scenario()
    with repo:
        res = naive_reverse_bfs(repo, config, max_nodes_expanded=50)

    assert res.hit_safety_cap is True
    assert res.nodes_expanded == 50
    assert res.edges_scanned >= 600


def test_suspect_itself_is_supernode_halts_cleanly() -> None:
    """If suspect_hash itself is marked supernode, investigate halts with 0 expansions."""
    repo = SQLiteGraphRepository(":memory:")
    with repo:
        repo.upsert_node_profile(
            NodeProfile("mega_hub", "BANK_1", 1000, 1000, True, "CLEAN")
        )
        res = investigate(
            repo,
            InvestigationConfig("mega_hub", ANCHOR_TIME_MS, 1_000_000),
        )
    assert res.stopped_supernodes == ["mega_hub"]
    assert res.paths == []
    assert res.metrics.nodes_expanded == 0


def test_atm_out_cash_break_and_stale_cycle_window() -> None:
    """ATM_OUT flags CASH_BREAK and cycles older than cycle_alert_window_ms do not false-alert."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    with repo:
        # ATM_OUT cash break edge
        repo.insert_transaction(
            TransactionEdge(
                utr_id="UTR_ATM",
                from_hash="atm_terminal_9",
                to_hash="acc_h",
                amount_paise=1_000_000,
                timestamp_ms=t - 5 * MS_MIN,
                channel="ATM_OUT",
                origin_bank_id="BANK_1",
                encrypted_provenance=OPAQUE_BLOB,
            )
        )
        res_atm = investigate(
            repo,
            InvestigationConfig("acc_h", t, 1_000_000),
        )
        assert len(res_atm.paths) == 1
        assert "CASH_BREAK" in res_atm.paths[0].flags

    # Stale cycle closing across 36 hours (outside default 24h cycle_alert_window_ms)
    repo_stale = SQLiteGraphRepository(":memory:")
    with repo_stale:
        edges = [
            TransactionEdge("UTR_S1", "acc_a", "acc_b", 5_000_000, t - 40 * MS_HOUR, "IMPS", "B1", OPAQUE_BLOB),
            TransactionEdge("UTR_S2", "acc_b", "acc_a", 5_000_000, t - 4 * MS_HOUR, "IMPS", "B1", OPAQUE_BLOB),
            TransactionEdge("UTR_S3", "acc_a", "acc_h", 5_000_000, t - 2 * MS_MIN, "IMPS", "B1", OPAQUE_BLOB),
        ]
        repo_stale.insert_transactions(edges)
        res_stale = investigate(
            repo_stale,
            InvestigationConfig(
                suspect_hash="acc_h",
                anchor_time_ms=t,
                anchor_amount_paise=5_000_000,
                cycle_alert_window_ms=24 * MS_HOUR,
            ),
        )
    assert res_stale.cycles_detected == []
    assert all("CYCLE_DETECTED" not in p.flags for p in res_stale.paths)
    assert len(res_stale.paths) == 1
    assert [e.utr_id for e in res_stale.paths[0].edges] == ["UTR_S2", "UTR_S3"]


def test_cold_mule_chain_outranks_halted_supernode_refund() -> None:
    """An active multi-hop cold mule chain outranks a halted mega-merchant supernode refund."""
    repo, config, expected_utrs = build_four_hop_cold_mule_chain()
    t = config.anchor_time_ms
    with repo:
        repo.upsert_node_profile(
            NodeProfile("mega_merch", "BANK_M", 800, 300, True, "CLEAN")
        )
        repo.insert_transaction(
            TransactionEdge(
                utr_id="UTR_MERCH_REFUND",
                from_hash="mega_merch",
                to_hash="acc_h",
                amount_paise=config.anchor_amount_paise,
                timestamp_ms=t - 30_000,
                channel="IMPS",
                origin_bank_id="BANK_M",
                encrypted_provenance=OPAQUE_BLOB,
            )
        )
        res = investigate(repo, config)

    assert "mega_merch" in res.stopped_supernodes
    assert [e.utr_id for e in res.paths[0].edges] == expected_utrs
    assert "COLD_CHAIN" in res.paths[0].flags
    supernode_paths = [p for p in res.paths if "SUPERNODE_HALT" in p.flags]
    assert len(supernode_paths) == 1
    assert res.paths[0].confidence > supernode_paths[0].confidence

