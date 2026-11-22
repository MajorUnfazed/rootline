# Headwater Simulator (Member 1)

Member 1's deliverable: private bank ledger storage, the Clearing Switch ingestion
pipeline, the injectable privacy protocol, and a deterministic demo/benchmark
seeder for the Headwater privacy-blind interbank fraud investigation system.

The simulator writes directly into Member 2's frozen `SQLiteGraphRepository`
using its exact dataclasses and write helpers. Nothing in `graph_engine/` is
modified.

## Layout

```text
simulator/
├── __init__.py
├── protocols.py      # ProvenanceCrypto protocol + LocalDevCrypto fallback
├── bank_store.py     # Private bank schema, indexes, and BankStore
├── switch.py         # ClearingSwitch: LEGACY / PROVENANCE ingestion
├── seeder.py         # Deterministic 3-bank dataset + 6 scenarios
└── README.md
```

## Components

### Private bank schema (`bank_store.py`)

Two isolated bank-internal tables are created in the same SQLite database as
the blind graph. They are never read by the graph engine; only the switch reads
them.

| Table | Purpose | Key columns |
| --- | --- | --- |
| `bank_accounts` | Private KYC/account records | `account_id` PK, `account_hash` UNIQUE, `bank_id`, `home_branch_code`, `branch_district`, `customer_name`, `opened_at_ms` |
| `bank_local_ledgers` | Masked receiving-bank statements | `utr_id` PK, `receiving_bank_id`, `visible_source_branch`, `amount_paise`, `timestamp_ms` |

Indexes:

- `idx_bank_accounts_bank_branch` on `(bank_id, home_branch_code)`
- `idx_bank_accounts_district` on `(branch_district)`
- `idx_ledger_receiving_time` on `(receiving_bank_id, timestamp_ms DESC)`
- `idx_ledger_visible_branch` on `(visible_source_branch)`
- Implicit unique index on `bank_accounts.account_hash`

`BankStore` can share the repository connection:

```python
from graph_engine import SQLiteGraphRepository
from simulator import BankStore

repo = SQLiteGraphRepository("demo.sqlite")
store = BankStore(connection=repo.connection)
```

### Injectable privacy protocol (`protocols.py`)

`ProvenanceCrypto` is the boundary Member 3's AES-256-GCM implementation will
replace:

```python
class ProvenanceCrypto(Protocol):
    def hash_account(self, account_id: str) -> str: ...
    def encrypt_provenance(self, utr_id: str, payload: dict[str, object]) -> bytes: ...
```

`LocalDevCrypto` is a deterministic, development-only fallback:

- Salted SHA-256 account hashing.
- Compact key-sorted JSON provenance prefixed with `b"DEV:"`.
- Bound to `utr_id`; includes a dev-only `decrypt_provenance()` for assertions.

`LocalDevCrypto` is **not** confidential and must not be used in production.

### Clearing switch (`switch.py`)

`ClearingSwitch` ingests transfers into both the private bank ledger and the
blind graph.

```python
from simulator import ClearingSwitch, LocalDevCrypto, Transfer

switch = ClearingSwitch(
    repo,
    store,
    crypto=LocalDevCrypto(),
    supernode_threshold=500,
    mode="PROVENANCE",
)
```

`process_transfer(...)` performs:

1. Sender/receiver lookup and account-age calculation.
2. Provenance payload construction:
   `home_branch_code`, `branch_district`, `initiation_point_id`,
   `initiation_district`, `account_age_days`.
3. `PROVENANCE` mode encrypts the payload; `LEGACY` mode strips it to `b""`.
4. `TransactionEdge` insertion and masked `bank_local_ledgers` write.
5. Atomic relationship increments (`tx_count`, `first_seen_ms`,
   `last_seen_ms`, `total_volume_paise`).
6. Node-profile refresh using unique 7-day counterparties; `is_supernode`
   flips when `in_degree_7d >= supernode_threshold`.

`process_batch(transfers)` is the high-speed path used by the seeder. It accepts
`Transfer` objects or 7/8-field tuples and returns the number of ingested rows.

Mode can be toggled at runtime:

```python
switch.mode = "LEGACY"
switch.mode = "PROVENANCE"
```

### Seeder (`seeder.py`)

```python
from simulator import seed_demo_database

manifest = seed_demo_database(
    "demo.sqlite",
    crypto=None,          # defaults to LocalDevCrypto
    mode="PROVENANCE",
    seed=42,
)
```

The default dataset contains:

- 3 banks: `BANK_A`, `BANK_B`, `BANK_C`
- 15 branches per bank (45 total; `BANKA-BR042` is in Chennai)
- 1,500 normal customers
- 15,000 normal background transfers
- 6 named ground-truth scenarios

`SeedManifest` exposes scenario ground truth through attributes and mapping
access:

```python
scenario = manifest.mule_ring_br042
scenario = manifest["mule_ring_br042"]

scenario.suspect_hash
scenario.suspect_account_id
scenario.anchor_time_ms
scenario.anchor_amount_paise
scenario.account_ids["H1"]
scenario.hashes["H1"]
scenario.utr_ids["hop1"]
scenario.extra["chain_utr_ids"]
```

### Planted scenarios

| Scenario | Suspect | Anchor amount | Pattern | Expected engine behavior |
| --- | --- | --- | --- | --- |
| `mule_ring_br042` | `H1` | ₹1,00,000 | 4-hop cold chain from `BANKA-BR042`, ATM-TVM initiation mismatch, accomplice `K1` | Top path is the 4 UTRs with `COLD_CHAIN` |
| `split_recombine` | `H2` | ₹1,00,000 | Four ₹25,000 cold legs merging within 15 minutes | 4 paths flagged `SPLIT_RECOMBINE` + `COLD_CHAIN` |
| `round_trip_cycle` | `H3` | ₹50,000 | `A -> B -> C -> A -> H3` inside 15 minutes | One cycle detected; `CYCLE_DETECTED` path |
| `supernode_refund` | `H4` | ₹50,000 | Merchant with `in_degree_7d = 600` refunds; separate cold inflow | Merchant in `stopped_supernodes`; cold path outranks `SUPERNODE_HALT` refund |
| `friend_bill_split` | `H5` | ₹8,000 | 4 friends, 10 recurring transfers each over 90 days, then ₹8,000 payout | 4 low-confidence paths; no `SPLIT_RECOMBINE` or `COLD_CHAIN` |
| `commingled_salary` | `H6` | ₹49,500 | Recurring salary plus cold transfer 3 minutes before payout | Cold path ranks above salary path |

## Verification

Run the full suite from the repository root:

```powershell
python -m pytest -v
```

Expected result:

```text
39 passed
```

Targeted runs:

```powershell
python -m pytest tests/test_simulator.py -v
python -m pytest tests/test_engine.py -v
```

### Acceptance criteria mapping

| Acceptance criterion | Covering tests |
| --- | --- |
| Legacy vs. Provenance toggle | `test_clearing_switch_legacy_vs_provenance_toggle`, `test_seeded_legacy_mode_strips_all_provenance`, `test_seeded_provenance_payload_carries_branch_and_initiation_district` |
| State maintenance | `test_clearing_switch_maintains_relationships_and_supernodes`, `test_clearing_switch_process_batch_and_validation` |
| End-to-end engine integration | `test_seeded_scenarios_integrate_with_graph_engine` |
| Seeder speed | `test_seed_demo_database_completes_under_three_seconds` |
| Determinism | `test_seed_demo_database_manifest_and_determinism` |
| Schema and indexes | `test_bank_schema_tables_and_constraints`, `test_bank_schema_indexes_cover_expected_access_paths` |

### Measured performance

On the development machine (Windows, Python 3.14, SQLite):

- Full seeder: approximately **0.48 s** for 15,675 transactions.
- Acceptance limit: **under 3 s**.
- Bulk ingestion design target: 20,000+ transactions under 2 s.

### Determinism

Re-seeding with the same `seed` produces identical:

- account IDs and account hashes
- scenario UTRs and anchor timestamps
- scenario suspect hashes and account mappings

The seeder resets the target database file before writing, so repeated runs do
not accumulate duplicate rows.

## Manual verification example

```python
from graph_engine import InvestigationConfig, SQLiteGraphRepository, investigate
from simulator import seed_demo_database

manifest = seed_demo_database("demo.sqlite")
scenario = manifest.mule_ring_br042

repo = SQLiteGraphRepository("demo.sqlite")
try:
    result = investigate(
        repo,
        InvestigationConfig(
            suspect_hash=scenario.suspect_hash,
            anchor_time_ms=scenario.anchor_time_ms,
            anchor_amount_paise=scenario.anchor_amount_paise,
        ),
    )
    print(result.paths[0].to_dict())
finally:
    repo.close()
```

## Caveats

1. `LocalDevCrypto` is a development fallback, not real encryption. Inject
   Member 3's AES-256-GCM `ProvenanceCrypto` for production.
2. `ClearingSwitch` requires `BankStore` to share the repository connection;
   all edge, ledger, relationship, and profile writes are committed in one
   transaction, so a failed transfer leaves no partial state.
3. Transfers with empty `utr_id`, negative `timestamp_ms`/`amount_paise`,
   self-transfers, or duplicate UTRs are rejected before any write.
4. `seed_demo_database(":memory:")` returns a manifest but closes the in-memory
   database afterward. Use a file path when the graph must be queried later.
5. The seeder resets only empty files or existing Headwater demo databases;
   symlinked, non-file, and unrelated SQLite paths are rejected. On Windows, an
   open handle on the database will block reseeding.
6. LEGACY edges carry an empty provenance blob, but the graph engine currently
   reports `provenance_locked=True` for every scored edge because it does not
   inspect the blob. This is outside the simulator boundary.
