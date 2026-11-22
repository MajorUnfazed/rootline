"""Reusable deterministic graph fixtures for Headwater Temporal Graph Engine tests."""

from __future__ import annotations

from graph_engine.models import (
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    TransactionEdge,
)
from graph_engine.repository import SQLiteGraphRepository

ANCHOR_TIME_MS = 1_795_332_000_000
MS_SEC = 1_000
MS_MIN = 60 * MS_SEC
MS_HOUR = 60 * MS_MIN
MS_DAY = 24 * MS_HOUR

OPAQUE_BLOB = b"\xde\xad\xbe\xef\x01\x02\x03\x04encrypted-branch-tag"


def _add_cold_edge(
    repo: SQLiteGraphRepository,
    *,
    utr_id: str,
    from_hash: str,
    to_hash: str,
    amount_paise: int,
    timestamp_ms: int,
    channel: str = "IMPS",
    origin_bank_id: str = "BANK_A",
) -> None:
    repo.insert_transaction(
        TransactionEdge(
            utr_id=utr_id,
            from_hash=from_hash,
            to_hash=to_hash,
            amount_paise=amount_paise,
            timestamp_ms=timestamp_ms,
            channel=channel,
            origin_bank_id=origin_bank_id,
            encrypted_provenance=OPAQUE_BLOB,
        )
    )
    repo.upsert_relationship(
        RelationshipEdge(
            from_hash=from_hash,
            to_hash=to_hash,
            tx_count=1,
            first_seen_ms=timestamp_ms,
            last_seen_ms=timestamp_ms,
            total_volume_paise=amount_paise,
        )
    )


def _add_recurring_edge(
    repo: SQLiteGraphRepository,
    *,
    utr_id: str,
    from_hash: str,
    to_hash: str,
    amount_paise: int,
    timestamp_ms: int,
    tx_count: int,
    age_days: int,
    channel: str = "UPI",
    origin_bank_id: str = "BANK_B",
) -> None:
    repo.insert_transaction(
        TransactionEdge(
            utr_id=utr_id,
            from_hash=from_hash,
            to_hash=to_hash,
            amount_paise=amount_paise,
            timestamp_ms=timestamp_ms,
            channel=channel,
            origin_bank_id=origin_bank_id,
            encrypted_provenance=OPAQUE_BLOB,
        )
    )
    repo.upsert_relationship(
        RelationshipEdge(
            from_hash=from_hash,
            to_hash=to_hash,
            tx_count=tx_count,
            first_seen_ms=timestamp_ms - age_days * MS_DAY,
            last_seen_ms=timestamp_ms,
            total_volume_paise=amount_paise * tx_count,
        )
    )


def build_four_hop_cold_mule_chain() -> tuple[SQLiteGraphRepository, InvestigationConfig, list[str]]:
    """Scenario 1: 4-Hop Cold Mule Chain (Branch 42 -> B -> C -> D -> H) with noise."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    # Planted 4-hop cold mule chain with mild fee skimming (~0.5% per hop)
    chain = [
        ("UTR_MULE_1", "branch_42", "acc_b", 10_150_000, t - 14 * MS_MIN, "IMPS", "BANK_1"),
        ("UTR_MULE_2", "acc_b", "acc_c", 10_100_000, t - 10 * MS_MIN, "IMPS", "BANK_2"),
        ("UTR_MULE_3", "acc_c", "acc_d", 10_050_000, t - 5 * MS_MIN, "IMPS", "BANK_3"),
        ("UTR_MULE_4", "acc_d", "acc_h", 10_000_000, t - 1 * MS_MIN, "IMPS", "BANK_4"),
    ]
    for utr, src, dst, amt, ts, ch, bank in chain:
        _add_cold_edge(
            repo,
            utr_id=utr,
            from_hash=src,
            to_hash=dst,
            amount_paise=amt,
            timestamp_ms=ts,
            channel=ch,
            origin_bank_id=bank,
        )

    # Background recurring/mismatched noise on H and D
    _add_recurring_edge(
        repo,
        utr_id="UTR_NOISE_1",
        from_hash="acc_friend_x",
        to_hash="acc_h",
        amount_paise=4_000_000,
        timestamp_ms=t - 18 * MS_HOUR,
        tx_count=12,
        age_days=120,
    )
    _add_recurring_edge(
        repo,
        utr_id="UTR_NOISE_2",
        from_hash="acc_vendor_y",
        to_hash="acc_d",
        amount_paise=9_500_000,
        timestamp_ms=t - 36 * MS_HOUR,
        tx_count=9,
        age_days=90,
    )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=10_000_000,
        max_depth=5,
    )
    expected_utrs = ["UTR_MULE_1", "UTR_MULE_2", "UTR_MULE_3", "UTR_MULE_4"]
    return repo, config, expected_utrs


def build_friends_vs_cold_funnel() -> tuple[
    tuple[SQLiteGraphRepository, InvestigationConfig],
    tuple[SQLiteGraphRepository, InvestigationConfig],
]:
    """Scenario 2: 4 recurring friends splitting ₹8,000 bill vs identical cold stranger funnel."""
    t = ANCHOR_TIME_MS
    anchor_amount = 800_000  # ₹8,000
    leg_amount = 200_000  # ₹2,000 each

    # Graph A: 4 recurring friends (tx_count >= 8, age > 60 days)
    friends_repo = SQLiteGraphRepository(":memory:")
    for i in range(1, 5):
        _add_recurring_edge(
            friends_repo,
            utr_id=f"UTR_FRIEND_{i}",
            from_hash=f"friend_{i}",
            to_hash="acc_h",
            amount_paise=leg_amount,
            timestamp_ms=t - (i * 3) * MS_MIN,
            tx_count=8 + i,
            age_days=65 + i * 10,
            channel="UPI",
            origin_bank_id="BANK_A",
        )
    friends_cfg = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=anchor_amount,
    )

    # Graph B: Identical amounts/timestamps from 4 cold strangers
    strangers_repo = SQLiteGraphRepository(":memory:")
    for i in range(1, 5):
        _add_cold_edge(
            strangers_repo,
            utr_id=f"UTR_STRANGER_{i}",
            from_hash=f"stranger_{i}",
            to_hash="acc_h",
            amount_paise=leg_amount,
            timestamp_ms=t - (i * 3) * MS_MIN,
            channel="UPI",
            origin_bank_id="BANK_A",
        )
    strangers_cfg = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=anchor_amount,
    )

    return (friends_repo, friends_cfg), (strangers_repo, strangers_cfg)


def build_split_and_recombine() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Scenario 3: ₹1,00,000 split into four ₹25,000 cold transfers merging into H,
    each fed by an upstream origin transfer."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    target_total = 10_000_000  # ₹1,00,000
    leg_amount = 2_500_000  # ₹25,000

    for i in range(1, 5):
        mule = f"mule_{i}"
        source = f"source_{i}"
        # Upstream funding into each mule (₹25,200 -> ₹25,000 leg)
        _add_cold_edge(
            repo,
            utr_id=f"UTR_SRC_{i}",
            from_hash=source,
            to_hash=mule,
            amount_paise=2_520_000,
            timestamp_ms=t - (25 + i * 2) * MS_MIN,
            channel="IMPS",
            origin_bank_id=f"BANK_{i}",
        )
        # Fan-in smurf leg into suspect H
        _add_cold_edge(
            repo,
            utr_id=f"UTR_LEG_{i}",
            from_hash=mule,
            to_hash="acc_h",
            amount_paise=leg_amount,
            timestamp_ms=t - (5 + i * 3) * MS_MIN,
            channel="IMPS",
            origin_bank_id=f"BANK_{i}",
        )

    # Unrelated cold noise transfer that should NOT be pulled into the exact 4-leg sum
    _add_cold_edge(
        repo,
        utr_id="UTR_UNRELATED",
        from_hash="noise_sender",
        to_hash="acc_h",
        amount_paise=1_200_000,
        timestamp_ms=t - 40 * MS_MIN,
        channel="UPI",
        origin_bank_id="BANK_9",
    )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=target_total,
        max_depth=4,
    )
    return repo, config


def build_round_tripping_cycle() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Scenario 4: Round-tripping cycle A -> B -> C -> A -> H within 24h alert window."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    amt = 5_000_000  # ₹50,000

    edges = [
        ("UTR_CYC_AB", "acc_a", "acc_b", amt, t - 20 * MS_MIN),
        ("UTR_CYC_BC", "acc_b", "acc_c", amt, t - 15 * MS_MIN),
        ("UTR_CYC_CA", "acc_c", "acc_a", amt, t - 10 * MS_MIN),
        ("UTR_CYC_AH", "acc_a", "acc_h", amt, t - 2 * MS_MIN),
    ]
    for utr, src, dst, amount, ts in edges:
        _add_cold_edge(
            repo,
            utr_id=utr,
            from_hash=src,
            to_hash=dst,
            amount_paise=amount,
            timestamp_ms=ts,
            channel="IMPS",
            origin_bank_id="BANK_CYC",
        )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=amt,
        max_depth=6,
    )
    return repo, config


def build_clock_skew_scenario() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Scenario 5: Upstream transfer A -> B timestamped 4s AFTER B -> H, plus ping-pong risk."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    amt = 3_000_000  # ₹30,000

    # Downstream transfer B -> H at T
    _add_cold_edge(
        repo,
        utr_id="UTR_SKEW_BH",
        from_hash="acc_b",
        to_hash="acc_h",
        amount_paise=amt,
        timestamp_ms=t,
        channel="IMPS",
        origin_bank_id="BANK_2",
    )
    # Upstream transfer A -> B timestamped 4 seconds AFTER B -> H (clock drift)
    _add_cold_edge(
        repo,
        utr_id="UTR_SKEW_AB",
        from_hash="acc_a",
        to_hash="acc_b",
        amount_paise=amt,
        timestamp_ms=t + 4 * MS_SEC,
        channel="IMPS",
        origin_bank_id="BANK_1",
    )
    # Adversarial reverse edge within clock-skew buffer to ensure no ping-pong loop
    _add_cold_edge(
        repo,
        utr_id="UTR_SKEW_BA_REVERSE",
        from_hash="acc_b",
        to_hash="acc_a",
        amount_paise=amt,
        timestamp_ms=t + 5 * MS_SEC,
        channel="IMPS",
        origin_bank_id="BANK_2",
    )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=amt,
        clock_skew_buffer_ms=10_000,
        max_depth=5,
    )
    return repo, config


def build_supernode_cutoff_scenario() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Scenario 6: Suspect H receives refund from mega-merchant (is_supernode=1)
    with 600 incoming customer transactions."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS
    amt = 5_000_000  # ₹50,000

    repo.upsert_node_profile(
        NodeProfile(
            account_hash="mega_merchant",
            bank_id="BANK_MERCH",
            in_degree_7d=600,
            out_degree_7d=120,
            is_supernode=True,
            status="CLEAN",
        )
    )
    repo.upsert_node_profile(
        NodeProfile(
            account_hash="acc_h",
            bank_id="BANK_H",
            in_degree_7d=2,
            out_degree_7d=1,
            is_supernode=False,
            status="FLAGGED_MULE",
        )
    )

    # Refund from mega-merchant to suspect H
    _add_cold_edge(
        repo,
        utr_id="UTR_REFUND_MH",
        from_hash="mega_merchant",
        to_hash="acc_h",
        amount_paise=amt,
        timestamp_ms=t - 5 * MS_MIN,
        channel="IMPS",
        origin_bank_id="BANK_MERCH",
    )

    # 600 innocent customers paying mega_merchant within the last hour
    customer_edges = [
        TransactionEdge(
            utr_id=f"UTR_CUST_{i:04d}",
            from_hash=f"cust_{i:04d}",
            to_hash="mega_merchant",
            amount_paise=50_000 + (i % 10) * 10_000,
            timestamp_ms=t - (6 + (i % 50)) * MS_MIN,
            channel="UPI",
            origin_bank_id="BANK_RETAIL",
            encrypted_provenance=OPAQUE_BLOB,
        )
        for i in range(600)
    ]
    repo.insert_transactions(customer_edges)

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=amt,
        max_depth=5,
    )
    return repo, config


def build_commingling_scenario() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Scenario 7: Middleman B mixes ₹50k recurring salary (2d ago) with ₹50k cold funds
    (3m ago), then sends ₹49.5k to suspect H."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    # B -> H: ₹49,500 cold transfer
    _add_cold_edge(
        repo,
        utr_id="UTR_MIX_BH",
        from_hash="acc_b",
        to_hash="acc_h",
        amount_paise=4_950_000,
        timestamp_ms=t - 1 * MS_MIN,
        channel="IMPS",
        origin_bank_id="BANK_B",
    )

    # Clean recurring salary: Employer -> B, ₹50,000, 2 days ago (recurring monthly)
    _add_recurring_edge(
        repo,
        utr_id="UTR_MIX_SALARY",
        from_hash="employer_corp",
        to_hash="acc_b",
        amount_paise=5_000_000,
        timestamp_ms=t - 48 * MS_HOUR,
        tx_count=14,
        age_days=400,
        channel="NEFT",
        origin_bank_id="BANK_CORP",
    )

    # Cold mule inflow: ColdOrigin -> B, ₹50,000, 3 minutes before B -> H
    _add_cold_edge(
        repo,
        utr_id="UTR_MIX_COLD",
        from_hash="cold_origin",
        to_hash="acc_b",
        amount_paise=5_000_000,
        timestamp_ms=t - 4 * MS_MIN,
        channel="IMPS",
        origin_bank_id="BANK_X",
    )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=4_950_000,
        max_depth=4,
    )
    return repo, config


def build_cash_break_scenario() -> tuple[SQLiteGraphRepository, InvestigationConfig]:
    """Extra scenario: Cash deposit at branch COUNTER terminates digital trail."""
    repo = SQLiteGraphRepository(":memory:")
    t = ANCHOR_TIME_MS

    # Even if an upstream edge exists behind cash_vault, traversal must halt at COUNTER
    _add_cold_edge(
        repo,
        utr_id="UTR_BEYOND_CASH",
        from_hash="should_not_be_reached",
        to_hash="branch_counter_07",
        amount_paise=5_000_000,
        timestamp_ms=t - 20 * MS_MIN,
        channel="NEFT",
        origin_bank_id="BANK_1",
    )
    _add_cold_edge(
        repo,
        utr_id="UTR_CASH_DEPOSIT",
        from_hash="branch_counter_07",
        to_hash="acc_b",
        amount_paise=5_000_000,
        timestamp_ms=t - 10 * MS_MIN,
        channel="COUNTER",
        origin_bank_id="BANK_1",
    )
    _add_cold_edge(
        repo,
        utr_id="UTR_TO_SUSPECT",
        from_hash="acc_b",
        to_hash="acc_h",
        amount_paise=4_950_000,
        timestamp_ms=t - 2 * MS_MIN,
        channel="IMPS",
        origin_bank_id="BANK_2",
    )

    config = InvestigationConfig(
        suspect_hash="acc_h",
        anchor_time_ms=t,
        anchor_amount_paise=4_950_000,
        max_depth=5,
    )
    return repo, config
