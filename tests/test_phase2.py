"""Deterministic Phase 2 tests: forward contagion, bidirectional bridge, conserved flow,
campaign fusion, Mermaid/DOT exporters, and CLI smoke tests."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from graph_engine import (
    ForwardTraceConfig,
    InvestigationConfig,
    NodeProfile,
    SQLiteGraphRepository,
    ScoreBreakdown,
    ScoredEdge,
    ScoredPath,
    allocate_conserved_flow,
    cli,
    format_ascii_report,
    investigate,
    investigate_campaign,
    to_dot,
    to_mermaid,
    trace_between,
    trace_forward,
)
from tests.fixtures import (
    ANCHOR_TIME_MS,
    MS_MIN,
    _add_cold_edge,
)


def _scored_edge(utr: str, src: str, dst: str, amt: int, ts: int) -> ScoredEdge:
    return ScoredEdge(
        utr_id=utr,
        from_hash=src,
        to_hash=dst,
        amount_paise=amt,
        timestamp_ms=ts,
        channel="IMPS",
        origin_bank_id="BANK_A",
        provenance_locked=True,
        hop_score=0.95,
        score_breakdown=ScoreBreakdown(time=0.98, amount=0.95, cold_edge=1.0),
    )


# ---------------------------------------------------------------------------
# 1. Forward Contagion Tracing (`trace_forward`)
# ---------------------------------------------------------------------------


def test_trace_forward_cash_out_supernode_and_cycle() -> None:
    """trace_forward recovers 4-hop ATM_OUT cash-out chain, halts at supernode,
    and detects a forward round-trip cycle without looping."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        # 4-hop cash-out chain: src -> f1 -> f2 -> f3 -> atm_01 (ATM_OUT)
        _add_cold_edge(repo, utr_id="UTR_F1", from_hash="src_0", to_hash="f1", amount_paise=10_000_000, timestamp_ms=t + 2 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_F2", from_hash="f1", to_hash="f2", amount_paise=9_900_000, timestamp_ms=t + 5 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_F3", from_hash="f2", to_hash="f3", amount_paise=9_800_000, timestamp_ms=t + 8 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_F4_ATM", from_hash="f3", to_hash="atm_01", amount_paise=9_750_000, timestamp_ms=t + 11 * MS_MIN, channel="ATM_OUT")
        # Edge past ATM_OUT that must never be reached
        _add_cold_edge(repo, utr_id="UTR_PAST_ATM", from_hash="atm_01", to_hash="unreachable", amount_paise=9_750_000, timestamp_ms=t + 15 * MS_MIN)

        # Supernode branch: src_0 -> mega_hub (with 50 outgoing edges that must NOT be scanned)
        repo.upsert_node_profile(NodeProfile("mega_hub", "BANK_M", 500, 500, True, "CLEAN"))
        _add_cold_edge(repo, utr_id="UTR_TO_SN", from_hash="src_0", to_hash="mega_hub", amount_paise=9_500_000, timestamp_ms=t + 3 * MS_MIN)
        for i in range(50):
            _add_cold_edge(repo, utr_id=f"UTR_SN_OUT_{i}", from_hash="mega_hub", to_hash=f"innocent_{i}", amount_paise=500_000, timestamp_ms=t + (4 + i % 10) * MS_MIN)

        # Forward cycle branch: src_0 -> cyc_a -> cyc_b -> cyc_a (secondary ₹65k flow)
        _add_cold_edge(repo, utr_id="UTR_CYC_1", from_hash="src_0", to_hash="cyc_a", amount_paise=6_500_000, timestamp_ms=t + 4 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_CYC_2", from_hash="cyc_a", to_hash="cyc_b", amount_paise=6_450_000, timestamp_ms=t + 7 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_CYC_3", from_hash="cyc_b", to_hash="cyc_a", amount_paise=6_400_000, timestamp_ms=t + 10 * MS_MIN)

        res = trace_forward(
            repo,
            ForwardTraceConfig(
                source_hash="src_0",
                anchor_time_ms=t,
                anchor_amount_paise=10_000_000,
                max_depth=5,
            ),
        )

    # 1. Top path is the 4-hop cash-out chain ending at ATM_OUT
    assert len(res.paths) >= 3
    top = res.paths[0]
    assert [e.utr_id for e in top.edges] == ["UTR_F1", "UTR_F2", "UTR_F3", "UTR_F4_ATM"]
    assert "CASH_OUT_ENDPOINT" in top.flags
    assert "COLD_CHAIN" in top.flags
    assert all(e.to_hash != "unreachable" for p in res.paths for e in p.edges)

    assert len(res.cash_out_endpoints) == 1
    ep = res.cash_out_endpoints[0]
    assert ep.utr_id == "UTR_F4_ATM"
    assert ep.to_hash == "atm_01"
    assert ep.channel == "ATM_OUT"

    # 2. Supernode halted without expanding its 50 outgoing edges
    assert res.stopped_supernodes == ["mega_hub"]
    assert any("SUPERNODE_HALT" in p.flags for p in res.paths)
    assert all(not e.to_hash.startswith("innocent_") for p in res.paths for e in p.edges)
    assert res.metrics.edges_scanned < 25

    # 3. Forward cycle caught cleanly
    assert len(res.cycles_detected) == 1
    assert res.cycles_detected[0].cycle_nodes == ("cyc_a", "cyc_b", "cyc_a")
    assert any("CYCLE_DETECTED" in p.flags for p in res.paths)

    # JSON serialization works cleanly
    payload = json.loads(json.dumps(res.to_dict()))
    assert payload["cash_out_endpoints"][0]["to_hash"] == "atm_01"
    assert payload["stopped_supernodes"] == ["mega_hub"]


# ---------------------------------------------------------------------------
# 2. Bidirectional Bridge Search (`trace_between`)
# ---------------------------------------------------------------------------


def test_trace_between_causal_bridge_and_non_causal_rejection() -> None:
    """trace_between recovers a 6-hop causal bridge and rejects a non-causal reversed bridge."""
    repo = SQLiteGraphRepository(":memory:")
    t0 = ANCHOR_TIME_MS
    amt = 5_000_000

    with repo:
        # Causal 6-hop chain: src -> m1 -> m2 -> m3 -> m4 -> m5 -> tgt
        causal_nodes = ["src", "m1", "m2", "m3", "m4", "m5", "tgt"]
        for i in range(6):
            _add_cold_edge(
                repo,
                utr_id=f"UTR_CAUSAL_{i+1}",
                from_hash=causal_nodes[i],
                to_hash=causal_nodes[i + 1],
                amount_paise=amt - i * 10_000,
                timestamp_ms=t0 + (i + 1) * 3 * MS_MIN,
            )

        # Non-causal 6-hop chain: timestamp drops backwards by 30 minutes at midpoint bad3!
        bad_nodes = ["src", "bad1", "bad2", "bad3", "bad4", "bad5", "tgt"]
        bad_times = [
            t0 + 40 * MS_MIN,
            t0 + 42 * MS_MIN,
            t0 + 44 * MS_MIN,  # arrives at bad3 at T+44m
            t0 + 10 * MS_MIN,  # departs bad3 at T+10m (NON-CAUSAL!)
            t0 + 12 * MS_MIN,
            t0 + 14 * MS_MIN,
        ]
        for i in range(6):
            _add_cold_edge(
                repo,
                utr_id=f"UTR_NONCAUSAL_{i+1}",
                from_hash=bad_nodes[i],
                to_hash=bad_nodes[i + 1],
                amount_paise=amt,
                timestamp_ms=bad_times[i],
            )

        res = trace_between(
            repo,
            source_hash="src",
            target_hash="tgt",
            start_time_ms=t0,
            end_time_ms=t0 + 60 * MS_MIN,
            amount_paise=amt,
            max_depth=6,
            beam_width=25,
        )

    assert len(res.bridge_paths) == 1
    top = res.bridge_paths[0]
    assert [e.utr_id for e in top.edges] == [f"UTR_CAUSAL_{i}" for i in range(1, 7)]
    assert res.meeting_nodes == ["m3"]
    assert top.confidence > 0.85

    # Non-causal path must be completely rejected
    for p in res.bridge_paths:
        assert not any(e.utr_id.startswith("UTR_NONCAUSAL_") for e in p.edges)

    payload = json.loads(json.dumps(res.to_dict()))
    assert payload["meeting_nodes"] == ["m3"]


def test_trace_between_expands_fewer_nodes_than_unidirectional() -> None:
    """On a branching 6-hop graph, bidirectional meet-in-the-middle expands strictly fewer
    nodes than unidirectional forward search."""
    repo = SQLiteGraphRepository(":memory:")
    t0 = ANCHOR_TIME_MS
    amt = 4_000_000

    with repo:
        # True 6-hop bridge: src -> h1 -> h2 -> h3 -> h4 -> h5 -> tgt
        chain = ["src", "h1", "h2", "h3", "h4", "h5", "tgt"]
        for i in range(6):
            _add_cold_edge(
                repo,
                utr_id=f"UTR_BR_{i+1}",
                from_hash=chain[i],
                to_hash=chain[i + 1],
                amount_paise=amt,
                timestamp_ms=t0 + (i + 1) * 2 * MS_MIN,
            )

        # Build a symmetric branching decoy tree out of src (depth 4) so unidirectional
        # forward search expands many decoy branches before reaching depth 6.
        uid = 0
        frontier = ["src"]
        for d in range(4):
            next_frontier: list[str] = []
            for parent in frontier:
                for b in range(3):
                    uid += 1
                    child = f"decoy_d{d}_{uid}"
                    _add_cold_edge(
                        repo,
                        utr_id=f"UTR_DEC_{uid}",
                        from_hash=parent,
                        to_hash=child,
                        amount_paise=amt,
                        timestamp_ms=t0 + (d + 1) * 2 * MS_MIN,
                    )
                    next_frontier.append(child)
            frontier = next_frontier[:25]

        bidir = trace_between(
            repo,
            source_hash="src",
            target_hash="tgt",
            start_time_ms=t0,
            end_time_ms=t0 + 30 * MS_MIN,
            amount_paise=amt,
            max_depth=6,
            beam_width=40,
        )
        unidir = trace_forward(
            repo,
            ForwardTraceConfig(
                source_hash="src",
                anchor_time_ms=t0,
                anchor_amount_paise=amt,
                max_depth=6,
                beam_width=40,
            ),
        )

    assert len(bidir.bridge_paths) == 1
    assert [e.utr_id for e in bidir.bridge_paths[0].edges] == [f"UTR_BR_{i}" for i in range(1, 7)]
    assert bidir.metrics.nodes_expanded < unidir.metrics.nodes_expanded


# ---------------------------------------------------------------------------
# 3. Capacity-Constrained Temporal Flow Conservation (`allocate_conserved_flow`)
# ---------------------------------------------------------------------------


def test_allocate_conserved_flow_caps_bottleneck_and_convergent_origin() -> None:
    """Single ₹50,000 bottleneck A -> B feeding two ₹40,000 legs into H (anchor ₹80,000)
    must strictly cap attribution from A at ₹50,000 and flag UTR_AB as saturated."""
    t = ANCHOR_TIME_MS
    shared_ab = _scored_edge("UTR_AB", "acc_a", "acc_b", 5_000_000, t - 10 * MS_MIN)
    leg_1 = _scored_edge("UTR_BH1", "acc_b", "acc_h", 4_000_000, t - 3 * MS_MIN)
    leg_2 = _scored_edge("UTR_BH2", "acc_b", "acc_h", 4_000_000, t - 2 * MS_MIN)

    p1 = ScoredPath(path_id="P1", confidence=0.95, flags=["COLD_CHAIN"], edges=[shared_ab, leg_1])
    p2 = ScoredPath(path_id="P2", confidence=0.90, flags=["COLD_CHAIN"], edges=[shared_ab, leg_2])

    summary = allocate_conserved_flow([p1, p2], anchor_amount_paise=8_000_000)

    assert summary.total_attributed_paise == 5_000_000
    assert summary.unexplained_paise == 3_000_000
    assert summary.per_origin_attributed_paise == {"acc_a": 5_000_000}
    assert summary.per_path_attributed_paise == {"P1": 4_000_000, "P2": 1_000_000}
    assert "UTR_AB" in summary.bottleneck_utrs
    assert "UTR_BH1" in summary.bottleneck_utrs

    # Also verify end-to-end inside investigate() on a diamond with a shared bottleneck
    repo = SQLiteGraphRepository(":memory:")
    with repo:
        # Origin A sends ₹25k to relay_1 and ₹25k to relay_2, BOTH merge into shared_mid,
        # which only sends ₹30k total downstream (split into two paths via c1, c2 -> H).
        # Wait: even simpler — Origin A sends ₹50k to mid_m, which splits ₹40k -> c1 -> H and ₹40k -> c2 -> H
        # (with two distinct origin UTRs summing to ₹50k: ₹25k + ₹25k into mid_m -> c1, c2 -> H).
        _add_cold_edge(repo, utr_id="UTR_A_M1", from_hash="origin_a", to_hash="mid_m", amount_paise=2_500_000, timestamp_ms=t - 20 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_A_M2", from_hash="origin_a", to_hash="mid_m", amount_paise=2_500_000, timestamp_ms=t - 19 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_M_C1", from_hash="mid_m", to_hash="c1", amount_paise=4_000_000, timestamp_ms=t - 12 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_M_C2", from_hash="mid_m", to_hash="c2", amount_paise=4_000_000, timestamp_ms=t - 11 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_C1_H", from_hash="c1", to_hash="acc_h", amount_paise=4_000_000, timestamp_ms=t - 4 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_C2_H", from_hash="c2", to_hash="acc_h", amount_paise=4_000_000, timestamp_ms=t - 3 * MS_MIN)

        inv = investigate(repo, InvestigationConfig("acc_h", t, 8_000_000, max_depth=4))

    assert inv.flow_summary is not None
    assert inv.flow_summary.total_attributed_paise <= 5_000_000
    assert inv.flow_summary.per_origin_attributed_paise.get("origin_a", 0) <= 5_000_000
    if inv.convergent_origins:
        assert inv.convergent_origins[0].total_attributed_paise <= 5_000_000


# ---------------------------------------------------------------------------
# 4. Multi-Suspect Campaign Fusion (`investigate_campaign`)
# ---------------------------------------------------------------------------


def test_investigate_campaign_shared_origin_and_relay() -> None:
    """Links 3 independent suspects (H1, H2, H3) back to 1 shared origin and 1 shared relay,
    while excluding an unrelated 4th suspect (H4)."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        # Shared mastermind origin + shared relay mule feeding H1, H2, H3
        _add_cold_edge(repo, utr_id="UTR_C_O1", from_hash="kingpin_origin", to_hash="shared_mule", amount_paise=3_050_000, timestamp_ms=t - 15 * MS_MIN, origin_bank_id="BANK_K")
        _add_cold_edge(repo, utr_id="UTR_C_H1", from_hash="shared_mule", to_hash="suspect_h1", amount_paise=3_000_000, timestamp_ms=t - 4 * MS_MIN, origin_bank_id="BANK_M")

        _add_cold_edge(repo, utr_id="UTR_C_O2", from_hash="kingpin_origin", to_hash="shared_mule", amount_paise=4_050_000, timestamp_ms=t - 14 * MS_MIN, origin_bank_id="BANK_K")
        _add_cold_edge(repo, utr_id="UTR_C_H2", from_hash="shared_mule", to_hash="suspect_h2", amount_paise=4_000_000, timestamp_ms=t - 3 * MS_MIN, origin_bank_id="BANK_M")

        _add_cold_edge(repo, utr_id="UTR_C_O3", from_hash="kingpin_origin", to_hash="shared_mule", amount_paise=5_050_000, timestamp_ms=t - 13 * MS_MIN, origin_bank_id="BANK_K")
        _add_cold_edge(repo, utr_id="UTR_C_H3", from_hash="shared_mule", to_hash="suspect_h3", amount_paise=5_000_000, timestamp_ms=t - 2 * MS_MIN, origin_bank_id="BANK_M")

        # Unrelated 4th suspect H4 from an isolated origin and relay
        _add_cold_edge(repo, utr_id="UTR_ISO_1", from_hash="isolated_origin", to_hash="isolated_relay", amount_paise=2_050_000, timestamp_ms=t - 12 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_ISO_2", from_hash="isolated_relay", to_hash="suspect_h4", amount_paise=2_000_000, timestamp_ms=t - 1 * MS_MIN)

        anchors = [
            InvestigationConfig("suspect_h1", t, 3_000_000),
            InvestigationConfig("suspect_h2", t, 4_000_000),
            InvestigationConfig("suspect_h3", t, 5_000_000),
            InvestigationConfig("suspect_h4", t, 2_000_000),
        ]
        campaign = investigate_campaign(repo, anchors, min_shared_suspects=2)

    assert len(campaign.shared_origins) == 1
    so = campaign.shared_origins[0]
    assert so.origin_hash == "kingpin_origin"
    assert so.suspect_count == 3
    assert so.suspect_hashes == ("suspect_h1", "suspect_h2", "suspect_h3")
    assert "suspect_h4" not in so.suspect_hashes
    assert so.combined_attributed_paise == 12_000_000

    assert len(campaign.shared_relays) == 1
    sr = campaign.shared_relays[0]
    assert sr.relay_hash == "shared_mule"
    assert sr.suspect_count == 3
    assert sr.suspect_hashes == ("suspect_h1", "suspect_h2", "suspect_h3")

    assert campaign.campaign_metrics.suspects_investigated == 4
    assert len(campaign.unified_edges) == 8

    # Clean JSON serialization
    payload = json.loads(json.dumps(campaign.to_dict()))
    assert payload["shared_origins"][0]["origin_hash"] == "kingpin_origin"
    assert payload["shared_origins"][0]["indicative_volume_paise"] == 12_000_000
    assert payload["shared_relays"][0]["relay_hash"] == "shared_mule"


def test_campaign_indicative_volume_nonzero_when_p1_saturates_conserved_flow() -> None:
    """A shared origin ranked #2 on two suspects still reports honest non-zero
    indicative_volume_paise even when P1 saturates 100% of conserved anchor flow."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        # For suspect_h1 (anchor ₹50k):
        # P1 is an unrelated exact ₹50k transfer 1 min ago (saturates 100% of conserved flow)
        _add_cold_edge(repo, utr_id="UTR_P1_H1", from_hash="local_p1_a", to_hash="suspect_h1", amount_paise=5_000_000, timestamp_ms=t - 1 * MS_MIN)
        # P2 is shared_mastermind -> relay_1 -> suspect_h1 (₹48k, 25 min ago -> ranks #2)
        _add_cold_edge(repo, utr_id="UTR_SM_R1", from_hash="shared_mastermind", to_hash="relay_1", amount_paise=4_850_000, timestamp_ms=t - 30 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_R1_H1", from_hash="relay_1", to_hash="suspect_h1", amount_paise=4_800_000, timestamp_ms=t - 25 * MS_MIN)

        # For suspect_h2 (anchor ₹60k):
        # P1 is an unrelated exact ₹60k transfer 1 min ago (saturates 100% of conserved flow)
        _add_cold_edge(repo, utr_id="UTR_P1_H2", from_hash="local_p1_b", to_hash="suspect_h2", amount_paise=6_000_000, timestamp_ms=t - 1 * MS_MIN)
        # P2 is shared_mastermind -> relay_2 -> suspect_h2 (₹58k, 25 min ago -> ranks #2)
        _add_cold_edge(repo, utr_id="UTR_SM_R2", from_hash="shared_mastermind", to_hash="relay_2", amount_paise=5_850_000, timestamp_ms=t - 30 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_R2_H2", from_hash="relay_2", to_hash="suspect_h2", amount_paise=5_800_000, timestamp_ms=t - 25 * MS_MIN)

        campaign = investigate_campaign(
            repo,
            [
                InvestigationConfig("suspect_h1", t, 5_000_000),
                InvestigationConfig("suspect_h2", t, 6_000_000),
            ],
            min_shared_suspects=2,
        )

    assert len(campaign.shared_origins) == 1
    so = campaign.shared_origins[0]
    assert so.origin_hash == "shared_mastermind"
    assert so.suspect_count == 2
    assert so.combined_attributed_paise == 0
    assert so.indicative_volume_paise == 4_800_000 + 5_800_000
    assert so.to_dict()["indicative_volume_paise"] == 10_600_000
    report = format_ascii_report(campaign)
    assert "traced=₹106,000 | conserved=₹0" in report


# ---------------------------------------------------------------------------
# 5. Exporters (Mermaid, DOT, ASCII) & CLI Smoke Tests
# ---------------------------------------------------------------------------


def test_exporters_mermaid_dot_and_ascii() -> None:
    """to_mermaid(), to_dot(), and format_ascii_report() emit valid structured output."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    with repo:
        repo.upsert_node_profile(NodeProfile("super_merch", "BANK_M", 600, 100, True, "CLEAN"))
        _add_cold_edge(repo, utr_id="UTR_E1", from_hash="orig_x", to_hash="mid_y", amount_paise=5_000_000, timestamp_ms=t - 10 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_E2", from_hash="mid_y", to_hash="suspect_z", amount_paise=4_950_000, timestamp_ms=t - 2 * MS_MIN)
        _add_cold_edge(repo, utr_id="UTR_E3_SN", from_hash="super_merch", to_hash="suspect_z", amount_paise=4_950_000, timestamp_ms=t - 1 * MS_MIN)

        inv = investigate(repo, InvestigationConfig("suspect_z", t, 4_950_000))

    mermaid_str = to_mermaid(inv)
    assert mermaid_str.startswith("flowchart LR")
    assert "suspect_z" in mermaid_str
    assert "super_merch" in mermaid_str
    assert "-->|" in mermaid_str
    assert "classDef supernode" in mermaid_str

    dot_str = to_dot(inv)
    assert dot_str.startswith("digraph HeadwaterGraph {")
    assert dot_str.endswith("}")
    assert "->" in dot_str
    assert "super_merch" in dot_str

    ascii_str = format_ascii_report(inv)
    assert "HEADWATER REVERSE INVESTIGATION REPORT" in ascii_str
    assert "Conserved Flow Attribution:" in ascii_str
    assert "Stopped Supernodes: super_merch" in ascii_str


def test_cli_demo_and_subcommands_smoke(capsys) -> None:
    """CLI demo and investigate/forward/bridge subcommands execute cleanly via cli.main()."""
    # 1. demo subcommand
    rc_demo = cli.main(["demo"])
    assert rc_demo == 0
    demo_out = capsys.readouterr().out
    assert "HEADWATER REVERSE INVESTIGATION REPORT" in demo_out
    assert "HEADWATER MULTI-SUSPECT CAMPAIGN FUSION REPORT" in demo_out
    assert "HEADWATER FORWARD CONTAGION REPORT" in demo_out
    assert "flowchart LR" in demo_out
    assert "mastermind_br42" in demo_out
    assert "atm_terminal_09" in demo_out

    # 2. investigate / forward / bridge against a real temp SQLite DB
    with tempfile.TemporaryDirectory(prefix="headwater_cli_test_") as tmp_str:
        db_path = Path(tmp_str) / "cli_test.sqlite"
        t = ANCHOR_TIME_MS
        with SQLiteGraphRepository(db_path) as repo:
            _add_cold_edge(repo, utr_id="UTR_CLI_1", from_hash="acct_a", to_hash="acct_b", amount_paise=2_000_000, timestamp_ms=t - 6 * MS_MIN)
            _add_cold_edge(repo, utr_id="UTR_CLI_2", from_hash="acct_b", to_hash="acct_c", amount_paise=1_980_000, timestamp_ms=t - 2 * MS_MIN)

        # investigate --format json
        rc_inv = cli.main([
            "investigate",
            "--db", str(db_path),
            "--suspect", "acct_c",
            "--time", str(t),
            "--amount", "1980000",
            "--format", "json",
        ])
        assert rc_inv == 0
        inv_json = json.loads(capsys.readouterr().out)
        assert inv_json["paths"][0]["edges"][0]["from_hash"] == "acct_a"
        assert inv_json["flow_summary"]["total_attributed_paise"] == 1_980_000

        # forward --format mermaid
        rc_fwd = cli.main([
            "forward",
            "--db", str(db_path),
            "--source", "acct_a",
            "--time", str(t - 10 * MS_MIN),
            "--amount", "2000000",
            "--format", "mermaid",
        ])
        assert rc_fwd == 0
        fwd_out = capsys.readouterr().out
        assert fwd_out.startswith("flowchart LR")
        assert "acct_c" in fwd_out

        # bridge --format json
        rc_br = cli.main([
            "bridge",
            "--db", str(db_path),
            "--source", "acct_a",
            "--target", "acct_c",
            "--start", str(t - 10 * MS_MIN),
            "--end", str(t),
            "--amount", "2000000",
            "--format", "json",
        ])
        assert rc_br == 0
        br_json = json.loads(capsys.readouterr().out)
        assert len(br_json["bridge_paths"]) == 1
        assert br_json["meeting_nodes"] == ["acct_b"]
