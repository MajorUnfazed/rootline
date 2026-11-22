"""Deterministic demo and benchmark dataset seeder for the Headwater simulator."""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from graph_engine.repository import SQLiteGraphRepository
from simulator.bank_store import BankAccount, BankStore
from simulator.protocols import LocalDevCrypto, ProvenanceCrypto
from simulator.switch import ClearingSwitch, Transfer

DEFAULT_ANCHOR_TIME_MS: int = 1_795_332_000_000
DEFAULT_SEED: int = 42
DEFAULT_MODE: str = "PROVENANCE"
SUPERNODE_THRESHOLD: int = 500
NORMAL_CUSTOMERS_PER_BANK: int = 500
BACKGROUND_TRANSFER_COUNT: int = 15_000

MS_SEC: int = 1_000
MS_MIN: int = 60 * MS_SEC
MS_HOUR: int = 60 * MS_MIN
MS_DAY: int = 24 * MS_HOUR

BANK_IDS: tuple[str, ...] = ("BANK_A", "BANK_B", "BANK_C")
BANK_PREFIX: dict[str, str] = {
    "BANK_A": "BANKA",
    "BANK_B": "BANKB",
    "BANK_C": "BANKC",
}
BANK_DISTRICTS: dict[str, tuple[str, ...]] = {
    "BANK_A": ("Chennai", "Kochi", "Bengaluru", "Mumbai", "Delhi"),
    "BANK_B": ("Kochi", "Chennai", "Thiruvananthapuram", "Hyderabad", "Mumbai"),
    "BANK_C": ("Bengaluru", "Chennai", "Kochi", "Pune", "Delhi"),
}
_DISTRICT_CODES: dict[str, str] = {
    "Chennai": "CHN",
    "Kochi": "KOC",
    "Bengaluru": "BLR",
    "Mumbai": "MUM",
    "Delhi": "DEL",
    "Thiruvananthapuram": "TVM",
    "Hyderabad": "HYD",
    "Pune": "PUN",
}
_FIRST_NAMES: tuple[str, ...] = (
    "Asha",
    "Ravi",
    "Meera",
    "Arjun",
    "Priya",
    "Karthik",
    "Nisha",
    "Vikram",
    "Ananya",
    "Rahul",
    "Sneha",
    "Aditya",
    "Divya",
    "Manoj",
    "Kavya",
    "Rohan",
    "Lakshmi",
    "Sanjay",
    "Pooja",
    "Naveen",
)
_LAST_NAMES: tuple[str, ...] = (
    "Rao",
    "Nair",
    "Sharma",
    "Menon",
    "Iyer",
    "Patel",
    "Reddy",
    "Kumar",
    "Pillai",
    "Gupta",
    "Verma",
    "Das",
    "Bhat",
    "Shetty",
    "Chopra",
)


@dataclass(frozen=True, slots=True)
class ScenarioManifest:
    """Ground-truth pointers for one planted scenario."""

    name: str
    suspect_account_id: str
    suspect_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    account_ids: dict[str, str]
    hashes: dict[str, str]
    utr_ids: dict[str, str]
    initiation_point_id: str | None = None
    initiation_district: str | None = None
    extra: dict[str, object] = field(default_factory=dict)

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)


@dataclass(frozen=True, slots=True)
class SeedManifest:
    """Result of :func:`seed_demo_database` with queryable ground truth."""

    db_path: str
    mode: str
    seed: int
    anchor_time_ms: int
    bank_count: int
    branch_count: int
    customer_count: int
    account_count: int
    transaction_count: int
    scenarios: dict[str, ScenarioManifest]

    def __getitem__(self, name: str) -> ScenarioManifest:
        return self.scenarios[name]

    def get(
        self, name: str, default: ScenarioManifest | None = None
    ) -> ScenarioManifest | None:
        return self.scenarios.get(name, default)

    @property
    def mule_ring_br042(self) -> ScenarioManifest:
        return self.scenarios["mule_ring_br042"]

    @property
    def split_recombine(self) -> ScenarioManifest:
        return self.scenarios["split_recombine"]

    @property
    def round_trip_cycle(self) -> ScenarioManifest:
        return self.scenarios["round_trip_cycle"]

    @property
    def supernode_refund(self) -> ScenarioManifest:
        return self.scenarios["supernode_refund"]

    @property
    def friend_bill_split(self) -> ScenarioManifest:
        return self.scenarios["friend_bill_split"]

    @property
    def commingled_salary(self) -> ScenarioManifest:
        return self.scenarios["commingled_salary"]


def _random_name(rng: random.Random) -> str:
    return f"{rng.choice(_FIRST_NAMES)} {rng.choice(_LAST_NAMES)}"


def _bank_branches(bank_id: str) -> dict[str, str]:
    prefix = BANK_PREFIX[bank_id]
    if bank_id == "BANK_A":
        numbers = list(range(1, 15)) + [42]
    else:
        numbers = list(range(1, 16))
    districts = BANK_DISTRICTS[bank_id]
    branches: dict[str, str] = {}
    for index, number in enumerate(numbers):
        code = f"{prefix}-BR{number:03d}"
        if bank_id == "BANK_A" and number == 42:
            branches[code] = "Chennai"
        else:
            branches[code] = districts[index % len(districts)]
    return branches


def _district_code(district: str) -> str:
    return _DISTRICT_CODES.get(district, district[:3].upper())


def _account_id(bank_id: str, index: int) -> str:
    return f"{BANK_PREFIX[bank_id]}-ACC-{index:06d}"


class _AccountFactory:
    """Creates scenario-only accounts in a private numeric range."""

    def __init__(self, crypto: ProvenanceCrypto, rng: random.Random) -> None:
        self._crypto = crypto
        self._rng = rng
        self.accounts: list[BankAccount] = []
        self._next_index: dict[str, int] = {bank_id: 900_001 for bank_id in BANK_IDS}

    def make(
        self,
        bank_id: str,
        branch_code: str,
        district: str,
        opened_at_ms: int,
    ) -> BankAccount:
        index = self._next_index[bank_id]
        self._next_index[bank_id] += 1
        account_id = _account_id(bank_id, index)
        account = BankAccount(
            account_id=account_id,
            account_hash=self._crypto.hash_account(account_id),
            bank_id=bank_id,
            home_branch_code=branch_code,
            branch_district=district,
            customer_name=_random_name(self._rng),
            opened_at_ms=opened_at_ms,
        )
        self.accounts.append(account)
        return account


def _build_normal_accounts(
    rng: random.Random,
    crypto: ProvenanceCrypto,
) -> list[BankAccount]:
    accounts: list[BankAccount] = []
    for bank_id in BANK_IDS:
        branches = _bank_branches(bank_id)
        branch_codes = list(branches)
        for index in range(1, NORMAL_CUSTOMERS_PER_BANK + 1):
            branch_code = rng.choice(branch_codes)
            opened_at_ms = DEFAULT_ANCHOR_TIME_MS - rng.randint(
                30 * MS_DAY, 5 * 365 * MS_DAY
            )
            account_id = _account_id(bank_id, index)
            accounts.append(
                BankAccount(
                    account_id=account_id,
                    account_hash=crypto.hash_account(account_id),
                    bank_id=bank_id,
                    home_branch_code=branch_code,
                    branch_district=branches[branch_code],
                    customer_name=_random_name(rng),
                    opened_at_ms=opened_at_ms,
                )
            )
    return accounts


def _build_background_transfers(
    rng: random.Random,
    accounts: list[BankAccount],
    count: int = BACKGROUND_TRANSFER_COUNT,
) -> list[Transfer]:
    transfers: list[Transfer] = []
    account_count = len(accounts)
    channels = ("UPI", "IMPS", "NEFT", "ATM_OUT", "COUNTER")
    weights = (55, 25, 10, 5, 5)
    for index in range(count):
        sender_index = rng.randrange(account_count)
        receiver_index = rng.randrange(account_count - 1)
        if receiver_index >= sender_index:
            receiver_index += 1
        sender = accounts[sender_index]
        receiver = accounts[receiver_index]
        channel = rng.choices(channels, weights=weights, k=1)[0]
        district = sender.branch_district
        transfers.append(
            Transfer(
                utr_id=f"UTR-BG-{index:06d}",
                from_account_id=sender.account_id,
                to_account_id=receiver.account_id,
                amount_paise=rng.randint(10_000, 5_000_000),
                timestamp_ms=DEFAULT_ANCHOR_TIME_MS
                - rng.randint(1 * MS_HOUR, 90 * MS_DAY),
                channel=channel,
                initiation_point_id=(
                    f"{channel}-{_district_code(district)}-{index:05d}"
                ),
                initiation_district=district,
            )
        )
    return transfers


def _transfer(
    utr_id: str,
    sender: BankAccount,
    receiver: BankAccount,
    amount_paise: int,
    timestamp_ms: int,
    channel: str,
    initiation_point_id: str,
    initiation_district: str,
) -> Transfer:
    return Transfer(
        utr_id=utr_id,
        from_account_id=sender.account_id,
        to_account_id=receiver.account_id,
        amount_paise=amount_paise,
        timestamp_ms=timestamp_ms,
        channel=channel,
        initiation_point_id=initiation_point_id,
        initiation_district=initiation_district,
    )


def _scenario_mule_ring(
    anchor: int,
    factory: _AccountFactory,
) -> tuple[list[Transfer], ScenarioManifest]:
    branch = "BANKA-BR042"
    branch_district = "Chennai"
    opened_at_ms = anchor - 3 * MS_DAY

    origin = factory.make("BANK_A", branch, branch_district, opened_at_ms)
    middle = factory.make("BANK_A", branch, branch_district, opened_at_ms + MS_HOUR)
    third = factory.make("BANK_A", branch, branch_district, opened_at_ms + 2 * MS_HOUR)
    fourth = factory.make("BANK_A", branch, branch_district, opened_at_ms + 3 * MS_HOUR)
    accomplice = factory.make(
        "BANK_A", branch, branch_district, opened_at_ms + 4 * MS_HOUR
    )
    suspect = factory.make(
        "BANK_C", "BANKC-BR003", "Bengaluru", anchor - 500 * MS_DAY
    )

    hop1_utr = "UTR-MR-HOP-1"
    hop2_utr = "UTR-MR-HOP-2"
    hop3_utr = "UTR-MR-HOP-3"
    hop4_utr = "UTR-MR-HOP-4"
    accomplice_utr = "UTR-MR-K1"

    t1 = anchor - 20 * MS_MIN
    t2 = anchor - 15 * MS_MIN
    t3 = anchor - 10 * MS_MIN
    t4 = anchor - 5 * MS_MIN

    transfers = [
        _transfer(
            hop1_utr,
            origin,
            middle,
            10_150_000,
            t1,
            "IMPS",
            "ATM-TVM-091",
            "Thiruvananthapuram",
        ),
        _transfer(
            hop2_utr,
            middle,
            third,
            10_100_000,
            t2,
            "IMPS",
            "IMPS-CHN-002",
            "Chennai",
        ),
        _transfer(
            hop3_utr,
            third,
            fourth,
            10_050_000,
            t3,
            "IMPS",
            "IMPS-CHN-003",
            "Chennai",
        ),
        _transfer(
            hop4_utr,
            fourth,
            suspect,
            10_000_000,
            t4,
            "IMPS",
            "IMPS-CHN-004",
            "Chennai",
        ),
        _transfer(
            accomplice_utr,
            middle,
            accomplice,
            1_000_000,
            t4 + 5 * MS_MIN,
            "IMPS",
            "IMPS-CHN-005",
            "Chennai",
        ),
    ]

    named_accounts = {
        "origin": origin,
        "mule_1": origin,
        "B": middle,
        "mule_2": middle,
        "C": third,
        "mule_3": third,
        "D": fourth,
        "mule_4": fourth,
        "H1": suspect,
        "suspect": suspect,
        "K1": accomplice,
        "accomplice": accomplice,
    }
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="mule_ring_br042",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=t4,
        anchor_amount_paise=10_000_000,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            "hop1": hop1_utr,
            "hop2": hop2_utr,
            "hop3": hop3_utr,
            "hop4": hop4_utr,
            "accomplice": accomplice_utr,
        },
        initiation_point_id="ATM-TVM-091",
        initiation_district="Thiruvananthapuram",
        extra={
            "branch_code": branch,
            "branch_district": branch_district,
            "chain_utr_ids": (hop1_utr, hop2_utr, hop3_utr, hop4_utr),
            "accomplice_utr_id": accomplice_utr,
        },
    )
    return transfers, manifest


def _scenario_split_recombine(
    anchor: int,
    factory: _AccountFactory,
) -> tuple[list[Transfer], ScenarioManifest]:
    branch = "BANKA-BR042"
    branch_district = "Chennai"
    opened_at_ms = anchor - 2 * MS_DAY

    mules = [
        factory.make("BANK_A", branch, branch_district, opened_at_ms)
        for _ in range(4)
    ]
    suspect = factory.make(
        "BANK_B", "BANKB-BR005", "Kochi", anchor - 600 * MS_DAY
    )
    source_specs = (
        ("BANK_A", "BANKA-BR010", "Kochi"),
        ("BANK_B", "BANKB-BR006", "Chennai"),
        ("BANK_C", "BANKC-BR007", "Bengaluru"),
        ("BANK_A", "BANKA-BR012", "Mumbai"),
    )
    sources = [
        factory.make(bank_id, branch_code, district, anchor - 400 * MS_DAY)
        for bank_id, branch_code, district in source_specs
    ]

    transfers: list[Transfer] = []
    source_utrs: list[str] = []
    leg_utrs: list[str] = []
    for index in range(4):
        source_utr = f"UTR-SR-SRC-{index + 1}"
        leg_utr = f"UTR-SR-LEG-{index + 1}"
        source_utrs.append(source_utr)
        leg_utrs.append(leg_utr)
        transfers.append(
            _transfer(
                source_utr,
                sources[index],
                mules[index],
                2_520_000,
                anchor - (60 - index * 10) * MS_MIN,
                "IMPS",
                f"IMPS-{_district_code(sources[index].branch_district)}-{index + 1}",
                sources[index].branch_district,
            )
        )
        transfers.append(
            _transfer(
                leg_utr,
                mules[index],
                suspect,
                2_500_000,
                anchor - (20 - index * 5) * MS_MIN,
                "IMPS",
                f"IMPS-CHN-{index + 10}",
                "Chennai",
            )
        )

    named_accounts: dict[str, BankAccount] = {"H2": suspect, "suspect": suspect}
    for index in range(4):
        named_accounts[f"mule_{index + 1}"] = mules[index]
        named_accounts[f"source_{index + 1}"] = sources[index]
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="split_recombine",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=anchor - 5 * MS_MIN,
        anchor_amount_paise=10_000_000,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            **{f"source_{index + 1}": utr for index, utr in enumerate(source_utrs)},
            **{f"leg_{index + 1}": utr for index, utr in enumerate(leg_utrs)},
        },
        extra={
            "leg_utr_ids": tuple(leg_utrs),
            "source_utr_ids": tuple(source_utrs),
        },
    )
    return transfers, manifest


def _scenario_round_trip_cycle(
    anchor: int,
    factory: _AccountFactory,
) -> tuple[list[Transfer], ScenarioManifest]:
    account_a = factory.make("BANK_A", "BANKA-BR002", "Chennai", anchor - 900 * MS_DAY)
    account_b = factory.make("BANK_B", "BANKB-BR003", "Kochi", anchor - 800 * MS_DAY)
    account_c = factory.make(
        "BANK_C", "BANKC-BR004", "Bengaluru", anchor - 700 * MS_DAY
    )
    suspect = factory.make("BANK_A", "BANKA-BR005", "Chennai", anchor - 600 * MS_DAY)

    amount = 5_000_000
    ab_utr = "UTR-RT-AB"
    bc_utr = "UTR-RT-BC"
    ca_utr = "UTR-RT-CA"
    ah_utr = "UTR-RT-AH3"
    transfers = [
        _transfer(
            ab_utr, account_a, account_b, amount, anchor - 12 * MS_MIN,
            "IMPS", "IMPS-CHN-201", "Chennai",
        ),
        _transfer(
            bc_utr, account_b, account_c, amount, anchor - 9 * MS_MIN,
            "IMPS", "IMPS-KOC-202", "Kochi",
        ),
        _transfer(
            ca_utr, account_c, account_a, amount, anchor - 6 * MS_MIN,
            "IMPS", "IMPS-BLR-203", "Bengaluru",
        ),
        _transfer(
            ah_utr, account_a, suspect, amount, anchor - 1 * MS_MIN,
            "IMPS", "IMPS-CHN-204", "Chennai",
        ),
    ]

    named_accounts = {
        "A": account_a,
        "B": account_b,
        "C": account_c,
        "H3": suspect,
        "suspect": suspect,
    }
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="round_trip_cycle",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=anchor - 1 * MS_MIN,
        anchor_amount_paise=amount,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            "A_B": ab_utr,
            "B_C": bc_utr,
            "C_A": ca_utr,
            "A_H3": ah_utr,
        },
        extra={"cycle_utr_ids": (ab_utr, bc_utr, ca_utr)},
    )
    return transfers, manifest


def _scenario_supernode_refund(
    anchor: int,
    factory: _AccountFactory,
    normal_accounts: list[BankAccount],
) -> tuple[list[Transfer], ScenarioManifest]:
    merchant = factory.make(
        "BANK_B", "BANKB-BR002", "Kochi", anchor - 1_200 * MS_DAY
    )
    suspect = factory.make(
        "BANK_C", "BANKC-BR004", "Bengaluru", anchor - 500 * MS_DAY
    )
    cold_a = factory.make("BANK_A", "BANKA-BR007", "Chennai", anchor - 4 * MS_DAY)
    cold_b = factory.make("BANK_A", "BANKA-BR007", "Chennai", anchor - 4 * MS_DAY)

    transfers: list[Transfer] = []
    customer_count = 600
    customers = normal_accounts[:customer_count]
    for index, customer in enumerate(customers):
        transfers.append(
            _transfer(
                f"UTR-SN-CUST-{index:04d}",
                customer,
                merchant,
                50_000 + (index % 10) * 10_000,
                anchor
                - (index % 160 + 1) * MS_HOUR
                - (index % 60) * MS_MIN,
                "UPI",
                f"UPI-{_district_code(customer.branch_district)}-{index:04d}",
                customer.branch_district,
            )
        )

    refund_utr = "UTR-SN-REFUND"
    cold_1_utr = "UTR-SN-COLD-1"
    cold_2_utr = "UTR-SN-COLD-2"
    transfers.extend(
        [
            _transfer(
                refund_utr,
                merchant,
                suspect,
                5_000_000,
                anchor - 5 * MS_MIN,
                "IMPS",
                "IMPS-KOC-301",
                "Kochi",
            ),
            _transfer(
                cold_1_utr,
                cold_a,
                cold_b,
                5_100_000,
                anchor - 20 * MS_MIN,
                "IMPS",
                "IMPS-CHN-302",
                "Chennai",
            ),
            _transfer(
                cold_2_utr,
                cold_b,
                suspect,
                5_000_000,
                anchor - 10 * MS_MIN,
                "IMPS",
                "IMPS-CHN-303",
                "Chennai",
            ),
        ]
    )

    named_accounts = {
        "merchant": merchant,
        "H4": suspect,
        "suspect": suspect,
        "cold_a": cold_a,
        "cold_b": cold_b,
    }
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="supernode_refund",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=anchor - 5 * MS_MIN,
        anchor_amount_paise=5_000_000,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            "refund": refund_utr,
            "cold_1": cold_1_utr,
            "cold_2": cold_2_utr,
        },
        extra={
            "customer_count": customer_count,
            "merchant_in_degree_7d": customer_count,
            "merchant_is_supernode": True,
        },
    )
    return transfers, manifest


def _scenario_friend_bill_split(
    anchor: int,
    factory: _AccountFactory,
) -> tuple[list[Transfer], ScenarioManifest]:
    friends = [
        factory.make("BANK_A", "BANKA-BR003", "Chennai", anchor - 800 * MS_DAY),
        factory.make("BANK_A", "BANKA-BR008", "Kochi", anchor - 800 * MS_DAY),
        factory.make("BANK_B", "BANKB-BR009", "Kochi", anchor - 800 * MS_DAY),
        factory.make("BANK_C", "BANKC-BR010", "Bengaluru", anchor - 800 * MS_DAY),
    ]
    suspect = factory.make(
        "BANK_B", "BANKB-BR011", "Chennai", anchor - 600 * MS_DAY
    )
    payout = factory.make(
        "BANK_C", "BANKC-BR012", "Bengaluru", anchor - 1_000 * MS_DAY
    )

    transfers: list[Transfer] = []
    last_utrs: list[str] = []
    for friend_index, friend in enumerate(friends, start=1):
        for occurrence in range(10):
            utr = f"UTR-FB-{friend_index}-{occurrence + 1:02d}"
            if occurrence == 9:
                timestamp_ms = anchor - friend_index * MS_MIN
                last_utrs.append(utr)
            else:
                timestamp_ms = (
                    anchor
                    - (90 - occurrence * 9) * MS_DAY
                    - friend_index * MS_HOUR
                )
            transfers.append(
                _transfer(
                    utr,
                    friend,
                    suspect,
                    200_000,
                    timestamp_ms,
                    "UPI",
                    f"UPI-{_district_code(friend.branch_district)}-{friend_index}{occurrence}",
                    friend.branch_district,
                )
            )

    payout_utr = "UTR-FB-PAYOUT"
    transfers.append(
        _transfer(
            payout_utr,
            suspect,
            payout,
            800_000,
            anchor + 2 * MS_MIN,
            "UPI",
            "UPI-CHN-401",
            "Chennai",
        )
    )

    named_accounts: dict[str, BankAccount] = {
        "H5": suspect,
        "suspect": suspect,
        "payout": payout,
    }
    for index, friend in enumerate(friends, start=1):
        named_accounts[f"friend_{index}"] = friend
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="friend_bill_split",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=anchor - 1 * MS_MIN,
        anchor_amount_paise=800_000,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            **{
                f"friend_{index}_last": utr
                for index, utr in enumerate(last_utrs, start=1)
            },
            "payout": payout_utr,
        },
        extra={
            "friend_tx_count": 10,
            "friend_leg_utr_ids": tuple(last_utrs),
        },
    )
    return transfers, manifest


def _scenario_commingled_salary(
    anchor: int,
    factory: _AccountFactory,
) -> tuple[list[Transfer], ScenarioManifest]:
    employer = factory.make(
        "BANK_C", "BANKC-BR002", "Bengaluru", anchor - 1_500 * MS_DAY
    )
    middleman = factory.make(
        "BANK_B", "BANKB-BR004", "Kochi", anchor - 800 * MS_DAY
    )
    cold_origin = factory.make(
        "BANK_A", "BANKA-BR010", "Kochi", anchor - 4 * MS_DAY
    )
    suspect = factory.make(
        "BANK_C", "BANKC-BR006", "Bengaluru", anchor - 600 * MS_DAY
    )

    transfers: list[Transfer] = []
    salary_utrs: list[str] = []
    for index in range(12):
        utr = f"UTR-CS-SAL-{index + 1:02d}"
        salary_utrs.append(utr)
        transfers.append(
            _transfer(
                utr,
                employer,
                middleman,
                5_000_000,
                anchor - 2 * MS_DAY - (11 - index) * 30 * MS_DAY,
                "NEFT",
                f"NEFT-BLR-{index + 1:02d}",
                "Bengaluru",
            )
        )

    cold_utr = "UTR-CS-COLD"
    payout_utr = "UTR-CS-PAYOUT"
    transfers.extend(
        [
            _transfer(
                cold_utr,
                cold_origin,
                middleman,
                5_000_000,
                anchor - 3 * MS_MIN,
                "IMPS",
                "IMPS-KOC-501",
                "Kochi",
            ),
            _transfer(
                payout_utr,
                middleman,
                suspect,
                4_950_000,
                anchor,
                "IMPS",
                "IMPS-KOC-502",
                "Kochi",
            ),
        ]
    )

    named_accounts = {
        "employer": employer,
        "middleman": middleman,
        "cold_origin": cold_origin,
        "H6": suspect,
        "suspect": suspect,
    }
    account_ids = {key: account.account_id for key, account in named_accounts.items()}
    hashes = {key: account.account_hash for key, account in named_accounts.items()}

    manifest = ScenarioManifest(
        name="commingled_salary",
        suspect_account_id=suspect.account_id,
        suspect_hash=suspect.account_hash,
        anchor_time_ms=anchor,
        anchor_amount_paise=4_950_000,
        account_ids=account_ids,
        hashes=hashes,
        utr_ids={
            "salary_last": salary_utrs[-1],
            "cold": cold_utr,
            "payout": payout_utr,
        },
        extra={"salary_utr_ids": tuple(salary_utrs)},
    )
    return transfers, manifest


_DEMO_TABLES: frozenset[str] = frozenset(
    {
        "transaction_edges",
        "relationship_edges",
        "node_profiles",
        "bank_accounts",
        "bank_local_ledgers",
    }
)


def _reset_database(db_path: str | Path) -> None:
    if str(db_path) == ":memory:":
        return
    path = Path(db_path)
    if path.is_symlink():
        raise ValueError(f"refusing to reset symlinked database path {str(path)!r}")
    candidates = [Path(str(path) + suffix) for suffix in ("", "-wal", "-shm")]
    for candidate in candidates:
        if candidate.exists() and not candidate.is_file():
            raise ValueError(
                f"refusing to reset non-file database path {str(candidate)!r}"
            )
    if path.exists() and path.stat().st_size > 0:
        try:
            connection = sqlite3.connect(str(path))
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            finally:
                connection.close()
        except sqlite3.DatabaseError as exc:
            raise ValueError(
                f"refusing to overwrite {str(path)!r}: not a SQLite database"
            ) from exc
        if not _DEMO_TABLES <= tables:
            raise ValueError(
                f"refusing to overwrite {str(path)!r}: not a Headwater demo database"
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    for candidate in candidates:
        candidate.unlink(missing_ok=True)


def seed_demo_database(
    db_path: str | Path,
    crypto: ProvenanceCrypto | None = None,
    mode: str = DEFAULT_MODE,
    seed: int = DEFAULT_SEED,
) -> SeedManifest:
    """Populate a deterministic 3-bank demo database and return ground truth."""
    normalized_mode = mode.upper() if isinstance(mode, str) else mode
    if normalized_mode not in {"LEGACY", "PROVENANCE"}:
        raise ValueError(
            f"Invalid mode {mode!r}; expected 'LEGACY' or 'PROVENANCE'"
        )

    crypto = crypto or LocalDevCrypto()
    rng = random.Random(seed)
    anchor = DEFAULT_ANCHOR_TIME_MS

    _reset_database(db_path)

    repo = SQLiteGraphRepository(db_path)
    bank_store = BankStore(connection=repo.connection)
    switch = ClearingSwitch(
        repo,
        bank_store,
        crypto,
        supernode_threshold=SUPERNODE_THRESHOLD,
        mode=normalized_mode,
    )

    try:
        normal_accounts = _build_normal_accounts(rng, crypto)
        factory = _AccountFactory(crypto, rng)

        scenario_builders = (
            _scenario_mule_ring(anchor, factory),
            _scenario_split_recombine(anchor, factory),
            _scenario_round_trip_cycle(anchor, factory),
            _scenario_supernode_refund(anchor, factory, normal_accounts),
            _scenario_friend_bill_split(anchor, factory),
            _scenario_commingled_salary(anchor, factory),
        )

        scenario_transfers: list[Transfer] = []
        manifests: dict[str, ScenarioManifest] = {}
        for transfers, manifest in scenario_builders:
            scenario_transfers.extend(transfers)
            manifests[manifest.name] = manifest

        background_transfers = _build_background_transfers(rng, normal_accounts)
        all_transfers = background_transfers + scenario_transfers

        all_accounts = normal_accounts + factory.accounts
        bank_store.insert_accounts(all_accounts)
        switch.process_batch(all_transfers)

        branch_count = sum(len(_bank_branches(bank_id)) for bank_id in BANK_IDS)
        return SeedManifest(
            db_path=str(db_path),
            mode=normalized_mode,
            seed=seed,
            anchor_time_ms=anchor,
            bank_count=len(BANK_IDS),
            branch_count=branch_count,
            customer_count=len(normal_accounts),
            account_count=len(all_accounts),
            transaction_count=len(all_transfers),
            scenarios=manifests,
        )
    finally:
        repo.close()
