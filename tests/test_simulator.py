"""Tests for the simulator's private bank schema, protocol, and store helpers."""

from __future__ import annotations

import json
import sqlite3
import time

import pytest

from graph_engine import (
    InvestigationConfig,
    SQLiteGraphRepository,
    investigate,
)
from simulator.bank_store import (
    BANK_SCHEMA_SQL,
    BankAccount,
    BankLedgerEntry,
    BankStore,
)
from simulator.protocols import (
    DEFAULT_DEV_SALT,
    DEV_PREFIX,
    LocalDevCrypto,
    ProvenanceCrypto,
)
from simulator.seeder import seed_demo_database
from simulator.switch import (
    ClearingSwitch,
    Transfer,
    infer_initiation_district,
)

ACCOUNT = BankAccount(
    account_id="SBIN-ACC-000142",
    account_hash="hash_000142",
    bank_id="BANK_A",
    home_branch_code="BANKA-BR042",
    branch_district="Chennai",
    customer_name="Asha Rao",
    opened_at_ms=1_700_000_000_000,
)


def _make_store() -> tuple[SQLiteGraphRepository, BankStore]:
    repo = SQLiteGraphRepository(":memory:")
    store = BankStore(connection=repo.connection)
    return repo, store


def test_bank_schema_tables_and_constraints() -> None:
    repo, store = _make_store()
    with repo:
        tables = {
            row[0]
            for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"bank_accounts", "bank_local_ledgers"} <= tables
        assert {"transaction_edges", "relationship_edges", "node_profiles"} <= tables

        account_cols = {
            row[1]: (row[2], row[3], row[5])
            for row in store.connection.execute("PRAGMA table_info(bank_accounts)")
        }
        assert account_cols == {
            "account_id": ("TEXT", 0, 1),
            "account_hash": ("TEXT", 1, 0),
            "bank_id": ("TEXT", 1, 0),
            "home_branch_code": ("TEXT", 1, 0),
            "branch_district": ("TEXT", 1, 0),
            "customer_name": ("TEXT", 1, 0),
            "opened_at_ms": ("INTEGER", 1, 0),
        }

        ledger_cols = {
            row[1]: (row[2], row[3], row[5])
            for row in store.connection.execute(
                "PRAGMA table_info(bank_local_ledgers)"
            )
        }
        assert ledger_cols == {
            "utr_id": ("TEXT", 0, 1),
            "receiving_bank_id": ("TEXT", 1, 0),
            "visible_source_branch": ("TEXT", 1, 0),
            "amount_paise": ("INTEGER", 1, 0),
            "timestamp_ms": ("INTEGER", 1, 0),
        }


def test_bank_schema_indexes_cover_expected_access_paths() -> None:
    repo, store = _make_store()
    with repo:
        account_indexes = {
            row[1] for row in store.connection.execute("PRAGMA index_list(bank_accounts)")
        }
        ledger_indexes = {
            row[1]
            for row in store.connection.execute("PRAGMA index_list(bank_local_ledgers)")
        }
        assert {"idx_bank_accounts_bank_branch", "idx_bank_accounts_district"} <= (
            account_indexes
        )
        assert {"idx_ledger_receiving_time", "idx_ledger_visible_branch"} <= (
            ledger_indexes
        )

        queries = {
            "account_hash": (
                "SELECT account_id FROM bank_accounts WHERE account_hash = ?",
                ("hash_000142",),
            ),
            "account_branch": (
                "SELECT account_id FROM bank_accounts "
                "WHERE bank_id = ? AND home_branch_code = ?",
                ("BANK_A", "BANKA-BR042"),
            ),
            "account_district": (
                "SELECT account_id FROM bank_accounts WHERE branch_district = ?",
                ("Chennai",),
            ),
            "ledger_bank_time": (
                "SELECT utr_id FROM bank_local_ledgers "
                "WHERE receiving_bank_id = ? AND timestamp_ms BETWEEN ? AND ? "
                "ORDER BY timestamp_ms DESC",
                ("BANK_B", 0, 10),
            ),
            "ledger_branch": (
                "SELECT utr_id FROM bank_local_ledgers "
                "WHERE visible_source_branch = ?",
                ("BANK_A-CENTRAL-HUB",),
            ),
        }
        for name, (sql, params) in queries.items():
            plan = " ".join(
                str(row)
                for row in store.connection.execute(
                    "EXPLAIN QUERY PLAN " + sql, params
                )
            )
            assert "USING INDEX" in plan, f"{name} is not index-backed: {plan}"
            assert "SCAN" not in plan, f"{name} falls back to a table scan: {plan}"


def test_bank_store_roundtrip_and_shared_connection() -> None:
    repo, store = _make_store()
    with repo:
        store.insert_account(ACCOUNT)
        assert store.get_account(ACCOUNT.account_id) == ACCOUNT
        assert store.get_account_by_hash(ACCOUNT.account_hash) == ACCOUNT
        assert store.get_accounts_at_branch("BANK_A", "BANKA-BR042") == [ACCOUNT]

        entry = BankLedgerEntry(
            utr_id="UTR_SCHEMA_1",
            receiving_bank_id="BANK_B",
            visible_source_branch="BANK_A-CENTRAL-HUB",
            amount_paise=2_500_000,
            timestamp_ms=1_795_332_000_000,
        )
        store.insert_ledger_entry(entry)
        assert store.get_ledger_entry(entry.utr_id) == entry
        assert store.get_ledger_entries_for_bank(
            "BANK_B", entry.timestamp_ms - 1, entry.timestamp_ms + 1
        ) == [entry]

        assert store.connection is repo.connection


def test_bank_store_bulk_inserts() -> None:
    repo, store = _make_store()
    accounts = [
        BankAccount(
            account_id=f"BANK_B-ACC-{i:06d}",
            account_hash=f"hash_b_{i:06d}",
            bank_id="BANK_B",
            home_branch_code=f"BANKB-BR{i % 15:03d}",
            branch_district="Kochi",
            customer_name=f"Customer {i}",
            opened_at_ms=1_700_000_000_000 + i,
        )
        for i in range(50)
    ]
    entries = [
        BankLedgerEntry(
            utr_id=f"UTR_BULK_{i:06d}",
            receiving_bank_id="BANK_C",
            visible_source_branch="BANK_B-CENTRAL-HUB",
            amount_paise=1_000 + i,
            timestamp_ms=1_795_332_000_000 + i,
        )
        for i in range(50)
    ]
    with repo:
        store.insert_accounts(accounts)
        store.insert_ledger_entries(entries)
        count_accounts = store.connection.execute(
            "SELECT COUNT(*) FROM bank_accounts"
        ).fetchone()[0]
        count_entries = store.connection.execute(
            "SELECT COUNT(*) FROM bank_local_ledgers"
        ).fetchone()[0]
    assert count_accounts == 50
    assert count_entries == 50


def test_bank_schema_enforces_primary_keys_uniqueness_and_checks() -> None:
    repo, store = _make_store()
    with repo:
        store.insert_account(ACCOUNT)

        with pytest.raises(sqlite3.IntegrityError):
            store.insert_account(ACCOUNT)

        duplicate_hash = BankAccount(
            account_id="SBIN-ACC-000143",
            account_hash=ACCOUNT.account_hash,
            bank_id="BANK_A",
            home_branch_code="BANKA-BR042",
            branch_district="Chennai",
            customer_name="Other",
            opened_at_ms=ACCOUNT.opened_at_ms,
        )
        with pytest.raises(sqlite3.IntegrityError):
            store.insert_account(duplicate_hash)

        with pytest.raises(sqlite3.IntegrityError):
            store.insert_ledger_entry(
                BankLedgerEntry(
                    utr_id="UTR_NEG_AMOUNT",
                    receiving_bank_id="BANK_B",
                    visible_source_branch="BANK_A-CENTRAL-HUB",
                    amount_paise=-1,
                    timestamp_ms=0,
                )
            )

        with pytest.raises(sqlite3.IntegrityError):
            store.insert_ledger_entry(
                BankLedgerEntry(
                    utr_id="UTR_NEG_TIME",
                    receiving_bank_id="BANK_B",
                    visible_source_branch="BANK_A-CENTRAL-HUB",
                    amount_paise=1,
                    timestamp_ms=-1,
                )
            )


def test_bank_schema_is_idempotent() -> None:
    repo, store = _make_store()
    with repo:
        store.init_schema()
        store.init_schema()
        tables = store.connection.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type = 'table' AND name IN ('bank_accounts', 'bank_local_ledgers')"
        ).fetchone()[0]
    assert tables == 2


def test_bank_schema_script_matches_exported_constant() -> None:
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(BANK_SCHEMA_SQL)
        names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type IN ('table', 'index') "
                "AND name IN ('bank_accounts', 'bank_local_ledgers', "
                "'idx_bank_accounts_bank_branch', 'idx_bank_accounts_district', "
                "'idx_ledger_receiving_time', 'idx_ledger_visible_branch')"
            )
        }
    finally:
        connection.close()
    assert names == {
        "bank_accounts",
        "bank_local_ledgers",
        "idx_bank_accounts_bank_branch",
        "idx_bank_accounts_district",
        "idx_ledger_receiving_time",
        "idx_ledger_visible_branch",
    }


# ---------------------------------------------------------------------------
# Injectable privacy protocol
# ---------------------------------------------------------------------------


def test_local_dev_crypto_conforms_to_provenance_protocol() -> None:
    crypto = LocalDevCrypto()
    assert isinstance(crypto, ProvenanceCrypto)
    assert crypto.salt == DEFAULT_DEV_SALT


def test_hash_account_is_deterministic_salted_and_opaque() -> None:
    crypto = LocalDevCrypto(salt="tenant-a")
    first = crypto.hash_account("SBIN-ACC-000142")
    assert first == crypto.hash_account("SBIN-ACC-000142")
    assert len(first) == 64
    assert all(char in "0123456789abcdef" for char in first)
    assert first != "SBIN-ACC-000142"
    assert first != crypto.hash_account("SBIN-ACC-000143")
    assert first != LocalDevCrypto(salt="tenant-b").hash_account("SBIN-ACC-000142")


def test_hash_account_is_case_sensitive() -> None:
    crypto = LocalDevCrypto()
    assert crypto.hash_account("acc-1") != crypto.hash_account("ACC-1")


def test_encrypt_provenance_is_prefixed_deterministic_and_utr_bound() -> None:
    crypto = LocalDevCrypto()
    payload = {
        "home_branch_code": "BANKA-BR042",
        "branch_district": "Chennai",
        "initiation_point_id": "ATM-TVM-091",
        "initiation_district": "Thiruvananthapuram",
        "account_age_days": 0,
    }
    blob = crypto.encrypt_provenance("UTR_DEV_1", payload)
    assert blob.startswith(DEV_PREFIX)
    assert blob == crypto.encrypt_provenance("UTR_DEV_1", payload)
    assert crypto.decrypt_provenance("UTR_DEV_1", blob) == payload
    assert blob != crypto.encrypt_provenance("UTR_DEV_2", payload)
    with pytest.raises(ValueError):
        crypto.decrypt_provenance("UTR_DEV_2", blob)


def test_encrypt_provenance_is_key_order_independent_and_utf8() -> None:
    crypto = LocalDevCrypto()
    first = crypto.encrypt_provenance("UTR_X", {"district": "Kochi", "age": 3})
    second = crypto.encrypt_provenance("UTR_X", {"age": 3, "district": "Kochi"})
    assert first == second

    district = "Thiruvananthapuram-é"
    blob = crypto.encrypt_provenance("UTR_Y", {"district": district})
    assert district.encode("utf-8") in blob


def test_decrypt_provenance_rejects_malformed_payloads() -> None:
    crypto = LocalDevCrypto()
    with pytest.raises(ValueError):
        crypto.decrypt_provenance("UTR_X", b"not-a-dev-blob")
    with pytest.raises(ValueError):
        crypto.decrypt_provenance("UTR_X", DEV_PREFIX + b"{not-json")
    with pytest.raises(ValueError):
        crypto.decrypt_provenance(
            "UTR_X", DEV_PREFIX + json.dumps({"utr_id": "UTR_X"}).encode("utf-8")
        )
    with pytest.raises(ValueError):
        crypto.decrypt_provenance(
            "UTR_X",
            DEV_PREFIX
            + json.dumps({"utr_id": "UTR_X", "payload": []}).encode("utf-8"),
        )


def test_local_dev_crypto_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        LocalDevCrypto(salt=b"")

    crypto = LocalDevCrypto()
    with pytest.raises(ValueError):
        crypto.hash_account("")
    with pytest.raises(ValueError):
        crypto.encrypt_provenance("", {})
    with pytest.raises(TypeError):
        crypto.encrypt_provenance("UTR_X", [("a", 1)])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        crypto.decrypt_provenance("", DEV_PREFIX + b"{}")


# ---------------------------------------------------------------------------
# Clearing switch
# ---------------------------------------------------------------------------

ANCHOR = 1_795_332_000_000


def _make_switch_accounts() -> tuple[
    SQLiteGraphRepository, BankStore, LocalDevCrypto, BankAccount, BankAccount
]:
    crypto = LocalDevCrypto()
    repo = SQLiteGraphRepository(":memory:")
    store = BankStore(connection=repo.connection)

    def account(
        account_id: str,
        bank_id: str,
        branch_code: str,
        district: str,
        opened_at_ms: int,
    ) -> BankAccount:
        return BankAccount(
            account_id=account_id,
            account_hash=crypto.hash_account(account_id),
            bank_id=bank_id,
            home_branch_code=branch_code,
            branch_district=district,
            customer_name=f"Customer {account_id}",
            opened_at_ms=opened_at_ms,
        )

    sender = account(
        "BANKA-ACC-000001", "BANK_A", "BANKA-BR042", "Chennai", 1_700_000_000_000
    )
    receiver = account(
        "BANKB-ACC-000001", "BANK_B", "BANKB-BR001", "Kochi", 1_650_000_000_000
    )
    store.insert_accounts([sender, receiver])
    return repo, store, crypto, sender, receiver


def test_infer_initiation_district() -> None:
    assert infer_initiation_district("ATM-TVM-091") == "Thiruvananthapuram"
    assert infer_initiation_district("UPI-CHN-001") == "Chennai"
    assert infer_initiation_district("IMPS-BLR-7") == "Bengaluru"
    assert infer_initiation_district("") == "UNKNOWN"
    assert infer_initiation_district("POS-XXX-1") == "UNKNOWN"


def test_clearing_switch_legacy_vs_provenance_toggle() -> None:
    repo, store, crypto, sender, receiver = _make_switch_accounts()
    with repo:
        legacy_switch = ClearingSwitch(repo, store, crypto, mode="LEGACY")
        edge = legacy_switch.process_transfer(
            "UTR-TOGGLE-LEGACY",
            sender.account_id,
            receiver.account_id,
            1_000_000,
            ANCHOR,
            "IMPS",
            "ATM-TVM-091",
        )
        assert edge.encrypted_provenance == b""

        ledger = store.get_ledger_entry("UTR-TOGGLE-LEGACY")
        assert ledger is not None
        assert ledger.visible_source_branch == "BANK_A-CENTRAL-HUB"
        assert ledger.receiving_bank_id == "BANK_B"

        stored = repo.connection.execute(
            "SELECT encrypted_provenance FROM transaction_edges WHERE utr_id = ?",
            ("UTR-TOGGLE-LEGACY",),
        ).fetchone()[0]
        assert bytes(stored) == b""

    repo, store, crypto, sender, receiver = _make_switch_accounts()
    with repo:
        provenance_switch = ClearingSwitch(repo, store, crypto, mode="PROVENANCE")
        edge = provenance_switch.process_transfer(
            "UTR-TOGGLE-PROVENANCE",
            sender.account_id,
            receiver.account_id,
            1_000_000,
            ANCHOR,
            "IMPS",
            "ATM-TVM-091",
        )
        assert edge.encrypted_provenance.startswith(DEV_PREFIX)
        payload = crypto.decrypt_provenance(
            "UTR-TOGGLE-PROVENANCE", edge.encrypted_provenance
        )
        assert payload["home_branch_code"] == "BANKA-BR042"
        assert payload["branch_district"] == "Chennai"
        assert payload["initiation_point_id"] == "ATM-TVM-091"
        assert payload["initiation_district"] == "Thiruvananthapuram"
        assert payload["account_age_days"] == (
            ANCHOR - sender.opened_at_ms
        ) // 86_400_000

        ledger = store.get_ledger_entry("UTR-TOGGLE-PROVENANCE")
        assert ledger is not None
        assert ledger.visible_source_branch == "BANK_A-CENTRAL-HUB"

        provenance_switch.mode = "legacy"
        assert provenance_switch.mode == "LEGACY"
        provenance_switch.mode = "PROVENANCE"
        with pytest.raises(ValueError):
            provenance_switch.mode = "BOGUS"


def test_clearing_switch_maintains_relationships_and_supernodes() -> None:
    crypto = LocalDevCrypto()
    repo = SQLiteGraphRepository(":memory:")
    store = BankStore(connection=repo.connection)

    def account(index: int) -> BankAccount:
        account_id = f"BANKA-ACC-{index:06d}"
        return BankAccount(
            account_id=account_id,
            account_hash=crypto.hash_account(account_id),
            bank_id="BANK_A",
            home_branch_code="BANKA-BR001",
            branch_district="Chennai",
            customer_name=f"Customer {index}",
            opened_at_ms=1_700_000_000_000,
        )

    sender = account(1)
    receiver = account(2)
    second_sender = account(3)
    third_sender = account(4)
    store.insert_accounts([sender, receiver, second_sender, third_sender])

    with repo:
        switch = ClearingSwitch(
            repo, store, crypto, supernode_threshold=3
        )
        for index, amount in enumerate((100_000, 200_000, 300_000)):
            switch.process_transfer(
                f"UTR-STATE-{index}",
                sender.account_id,
                receiver.account_id,
                amount,
                ANCHOR + index * 1_000,
                "UPI",
                "UPI-CHN-001",
            )

        relationship = repo.get_relationship(
            sender.account_hash, receiver.account_hash
        )
        assert relationship is not None
        assert relationship.tx_count == 3
        assert relationship.first_seen_ms == ANCHOR
        assert relationship.last_seen_ms == ANCHOR + 2_000
        assert relationship.total_volume_paise == 600_000

        profile = repo.get_node_profile(receiver.account_hash)
        assert profile is not None
        assert profile.in_degree_7d == 1
        assert profile.out_degree_7d == 0
        assert profile.is_supernode is False

        switch.process_transfer(
            "UTR-STATE-3",
            second_sender.account_id,
            receiver.account_id,
            100_000,
            ANCHOR + 3_000,
            "UPI",
            "UPI-CHN-002",
        )
        switch.process_transfer(
            "UTR-STATE-4",
            third_sender.account_id,
            receiver.account_id,
            100_000,
            ANCHOR + 4_000,
            "UPI",
            "UPI-CHN-003",
        )
        profile = repo.get_node_profile(receiver.account_hash)
        assert profile is not None
        assert profile.in_degree_7d == 3
        assert profile.is_supernode is True

        switch.process_transfer(
            "UTR-STATE-5",
            sender.account_id,
            receiver.account_id,
            100_000,
            ANCHOR + 5_000,
            "UPI",
            "UPI-CHN-004",
        )
        profile = repo.get_node_profile(receiver.account_hash)
        assert profile is not None
        assert profile.in_degree_7d == 3
        assert profile.is_supernode is True

        sender_profile = repo.get_node_profile(sender.account_hash)
        assert sender_profile is not None
        assert sender_profile.out_degree_7d == 1


def test_clearing_switch_process_batch_and_validation() -> None:
    crypto = LocalDevCrypto()
    repo = SQLiteGraphRepository(":memory:")
    store = BankStore(connection=repo.connection)

    def account(index: int, bank_id: str, branch_code: str, district: str) -> BankAccount:
        account_id = f"{bank_id}-ACC-{index:06d}"
        return BankAccount(
            account_id=account_id,
            account_hash=crypto.hash_account(account_id),
            bank_id=bank_id,
            home_branch_code=branch_code,
            branch_district=district,
            customer_name=f"Customer {index}",
            opened_at_ms=1_700_000_000_000,
        )

    first = account(1, "BANK_A", "BANKA-BR001", "Chennai")
    second = account(2, "BANK_B", "BANKB-BR001", "Kochi")
    third = account(3, "BANK_C", "BANKC-BR001", "Bengaluru")
    store.insert_accounts([first, second, third])

    with repo:
        switch = ClearingSwitch(repo, store, crypto)
        transfers = [
            Transfer(
                "UTR-BATCH-1",
                first.account_id,
                second.account_id,
                100_000,
                ANCHOR,
                "UPI",
                "UPI-CHN-001",
            ),
            Transfer(
                "UTR-BATCH-2",
                first.account_id,
                second.account_id,
                200_000,
                ANCHOR + 1_000,
                "UPI",
                "UPI-CHN-002",
            ),
            (
                "UTR-BATCH-3",
                second.account_id,
                third.account_id,
                300_000,
                ANCHOR + 2_000,
                "IMPS",
                "IMPS-KOC-001",
                "Kochi",
            ),
        ]
        assert switch.process_batch(transfers) == 3
        assert switch.process_batch([]) == 0

        relationship = repo.get_relationship(first.account_hash, second.account_hash)
        assert relationship is not None
        assert relationship.tx_count == 2
        assert relationship.total_volume_paise == 300_000

        ledgers = store.get_ledger_entries_for_bank(
            second.bank_id, ANCHOR, ANCHOR + 2_000
        )
        assert {entry.utr_id for entry in ledgers} == {
            "UTR-BATCH-1",
            "UTR-BATCH-2",
        }

        with pytest.raises(ValueError):
            switch.process_transfer(
                "UTR-MISSING-SENDER",
                "DOES-NOT-EXIST",
                first.account_id,
                1,
                ANCHOR,
                "UPI",
                "UPI-CHN-001",
            )
        with pytest.raises(ValueError):
            switch.process_batch(
                [
                    Transfer(
                        "UTR-BATCH-MISSING",
                        "DOES-NOT-EXIST",
                        first.account_id,
                        1,
                        ANCHOR,
                        "UPI",
                        "UPI-CHN-001",
                    )
                ]
            )
        with pytest.raises(ValueError):
            ClearingSwitch(repo, store, crypto, mode="NOT-A-MODE")
        with pytest.raises(ValueError):
            ClearingSwitch(repo, store, crypto, supernode_threshold=0)


# ---------------------------------------------------------------------------
# Seeder and end-to-end integration
# ---------------------------------------------------------------------------


def test_seed_demo_database_manifest_and_determinism(tmp_path) -> None:
    first = seed_demo_database(tmp_path / "first.db", seed=7)
    second = seed_demo_database(tmp_path / "second.db", seed=7)

    assert first.bank_count == 3
    assert first.branch_count == 45
    assert first.customer_count == 1_500
    assert first.account_count >= 1_500
    assert first.transaction_count >= 15_000
    assert set(first.scenarios) == {
        "mule_ring_br042",
        "split_recombine",
        "round_trip_cycle",
        "supernode_refund",
        "friend_bill_split",
        "commingled_salary",
    }

    assert first.account_count == second.account_count
    assert first.transaction_count == second.transaction_count
    for name, scenario in first.scenarios.items():
        other = second.scenarios[name]
        assert scenario.suspect_hash == other.suspect_hash
        assert scenario.anchor_time_ms == other.anchor_time_ms
        assert scenario.anchor_amount_paise == other.anchor_amount_paise
        assert scenario.utr_ids == other.utr_ids
        assert scenario.hashes == other.hashes


def test_seed_demo_database_completes_under_three_seconds(tmp_path) -> None:
    start = time.perf_counter()
    manifest = seed_demo_database(tmp_path / "speed.db")
    elapsed = time.perf_counter() - start
    assert elapsed < 3.0, f"seed_demo_database took {elapsed:.3f}s"
    assert manifest.transaction_count >= 15_000


def test_seeded_provenance_payload_carries_branch_and_initiation_district(
    tmp_path,
) -> None:
    manifest = seed_demo_database(tmp_path / "provenance.db", mode="PROVENANCE")
    repo = SQLiteGraphRepository(tmp_path / "provenance.db")
    try:
        utr_id = manifest.mule_ring_br042.utr_ids["hop1"]
        row = repo.connection.execute(
            "SELECT encrypted_provenance FROM transaction_edges WHERE utr_id = ?",
            (utr_id,),
        ).fetchone()
        assert row is not None
        blob = bytes(row[0])
        assert blob.startswith(DEV_PREFIX)
        payload = LocalDevCrypto().decrypt_provenance(utr_id, blob)
        assert payload["home_branch_code"] == "BANKA-BR042"
        assert payload["branch_district"] == "Chennai"
        assert payload["initiation_point_id"] == "ATM-TVM-091"
        assert payload["initiation_district"] == "Thiruvananthapuram"
        assert payload["account_age_days"] >= 0
    finally:
        repo.close()


def test_seeded_legacy_mode_strips_all_provenance(tmp_path) -> None:
    manifest = seed_demo_database(tmp_path / "legacy.db", mode="LEGACY")
    repo = SQLiteGraphRepository(tmp_path / "legacy.db")
    try:
        non_empty = repo.connection.execute(
            "SELECT COUNT(*) FROM transaction_edges "
            "WHERE length(encrypted_provenance) > 0"
        ).fetchone()[0]
        assert non_empty == 0

        total_ledgers = repo.connection.execute(
            "SELECT COUNT(*) FROM bank_local_ledgers"
        ).fetchone()[0]
        masked_ledgers = repo.connection.execute(
            "SELECT COUNT(*) FROM bank_local_ledgers "
            "WHERE visible_source_branch LIKE '%-CENTRAL-HUB'"
        ).fetchone()[0]
        assert total_ledgers == manifest.transaction_count
        assert masked_ledgers == total_ledgers
    finally:
        repo.close()


def test_seeded_scenarios_integrate_with_graph_engine(tmp_path) -> None:
    manifest = seed_demo_database(tmp_path / "integration.db")
    repo = SQLiteGraphRepository(tmp_path / "integration.db")
    try:
        assert repo.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

        # 1. Four-hop cold mule ring.
        scenario = manifest.mule_ring_br042
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        assert len(result.paths) >= 1
        top = result.paths[0]
        assert [edge.utr_id for edge in top.edges] == list(
            scenario.extra["chain_utr_ids"]
        )
        assert "COLD_CHAIN" in top.flags
        assert top.confidence > 0.80

        # 2. Split and recombine.
        scenario = manifest.split_recombine
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        split_paths = [path for path in result.paths if "SPLIT_RECOMBINE" in path.flags]
        assert len(split_paths) == 4
        assert {path.edges[-1].utr_id for path in split_paths} == set(
            scenario.extra["leg_utr_ids"]
        )
        for path in split_paths:
            assert "COLD_CHAIN" in path.flags
            assert path.confidence > 0.80
            assert len(path.edges) == 2

        # 3. Round-trip cycle.
        scenario = manifest.round_trip_cycle
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        assert len(result.cycles_detected) == 1
        cycle = result.cycles_detected[0]
        assert set(cycle.utr_ids) == set(scenario.extra["cycle_utr_ids"])
        assert any("CYCLE_DETECTED" in path.flags for path in result.paths)
        assert [edge.utr_id for edge in result.paths[0].edges] == [
            scenario.utr_ids["A_B"],
            scenario.utr_ids["B_C"],
            scenario.utr_ids["C_A"],
            scenario.utr_ids["A_H3"],
        ]

        # 4. Supernode refund vs. cold inflow.
        scenario = manifest.supernode_refund
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        assert scenario.hashes["merchant"] in result.stopped_supernodes
        refund_paths = [
            path
            for path in result.paths
            if any(edge.utr_id == scenario.utr_ids["refund"] for edge in path.edges)
        ]
        cold_paths = [
            path
            for path in result.paths
            if any(edge.utr_id == scenario.utr_ids["cold_2"] for edge in path.edges)
        ]
        assert len(refund_paths) == 1
        assert "SUPERNODE_HALT" in refund_paths[0].flags
        assert len(cold_paths) == 1
        assert cold_paths[0].confidence > refund_paths[0].confidence

        merchant_profile = repo.get_node_profile(scenario.hashes["merchant"])
        assert merchant_profile is not None
        assert merchant_profile.in_degree_7d == 600
        assert merchant_profile.is_supernode is True

        # 5. Recurring friends (negative control).
        scenario = manifest.friend_bill_split
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        assert len(result.paths) == 4
        assert max(path.confidence for path in result.paths) < 0.45
        for path in result.paths:
            assert "SPLIT_RECOMBINE" not in path.flags
            assert "COLD_CHAIN" not in path.flags

        # 6. Commingled salary vs. cold funds.
        scenario = manifest.commingled_salary
        result = investigate(
            repo,
            InvestigationConfig(
                scenario.suspect_hash,
                scenario.anchor_time_ms,
                scenario.anchor_amount_paise,
            ),
        )
        assert len(result.paths) == 2
        cold_path, salary_path = result.paths
        assert [edge.utr_id for edge in cold_path.edges] == [
            scenario.utr_ids["cold"],
            scenario.utr_ids["payout"],
        ]
        assert [edge.utr_id for edge in salary_path.edges] == [
            scenario.utr_ids["salary_last"],
            scenario.utr_ids["payout"],
        ]
        assert cold_path.confidence > 0.85
        assert salary_path.confidence < 0.60
        assert "COLD_CHAIN" in cold_path.flags
        assert "COLD_CHAIN" not in salary_path.flags
    finally:
        repo.close()
