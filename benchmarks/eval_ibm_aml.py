"""IBM Anti-Money Laundering (AML) evaluation harness for Headwater Temporal Graph Engine.

Compatible with Kaggle's IBM AML dataset (`HI-Small_Trans.csv` + `HI-Small_Patterns.txt`).
Includes `--synthetic-ibm-format` self-test mode that emits authentic IBM-format CSV and
Patterns.txt files into a temporary directory and runs the exact same parser and evaluator
end-to-end.

Usage:
    python benchmarks/eval_ibm_aml.py --synthetic-ibm-format
    python benchmarks/eval_ibm_aml.py --trans-csv HI-Small_Trans.csv --patterns-txt HI-Small_Patterns.txt
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Allow running directly as `python benchmarks/eval_ibm_aml.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from graph_engine import (  # noqa: E402
    InvestigationConfig,
    InvestigationResult,
    SQLiteGraphRepository,
    investigate,
)

IBM_PAYMENT_FORMAT_TO_CHANNEL: dict[str, str] = {
    "ACH": "NEFT",
    "Wire": "IMPS",
    "Cheque": "NEFT",
    "Credit Card": "UPI",
    "Cash": "COUNTER",
    "Reinvestment": "NEFT",
    "Bitcoin": "IMPS",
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


@dataclass(frozen=True, slots=True)
class PatternGroundTruth:
    """Extracted ground-truth laundering attempt from IBM Patterns.txt."""

    pattern_id: int
    typology: str
    origin_hashes: frozenset[str]
    terminal_suspect_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    pattern_nodes: frozenset[str]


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


def parse_ibm_csv_to_sqlite(
    csv_path: Path,
    db_path: Path,
    *,
    supernode_in_degree_threshold: int = 200,
) -> tuple[SQLiteGraphRepository, int]:
    """Ingest an IBM AML Trans.csv file into a SQLiteGraphRepository.

    Handles both Kaggle's raw duplicate header (`Account`, `Account`) and pandas-style
    (`Account`, `Account.1`), computes relationship aggregates, and classifies supernodes.
    """
    repo = SQLiteGraphRepository(db_path)
    conn = repo.connection
    conn.execute("PRAGMA synchronous=OFF;")
    conn.execute("PRAGMA cache_size=-128000;")

    tx_batch: list[tuple[object, ...]] = []
    rel_agg: dict[tuple[str, str], list[int]] = {}
    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}
    account_bank: dict[str, str] = {}

    total_rows = 0
    batch_limit = 50_000

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None or len(header) < 11:
            raise ValueError(f"Invalid IBM Trans.csv header in {csv_path}")

        for idx, row in enumerate(reader, start=1):
            if len(row) < 11:
                continue
            ts_ms = parse_ibm_timestamp_ms(row[0])
            from_bank = row[1].strip()
            from_acct = row[2].strip()
            to_bank = row[3].strip()
            to_acct = row[4].strip()
            amt_paid = float(row[7]) if row[7].strip() else float(row[5])
            amt_paise = max(1, int(round(amt_paid * 100.0)))
            channel = map_ibm_channel(row[9])

            from_hash = hash_ibm_account(from_bank, from_acct)
            to_hash = hash_ibm_account(to_bank, to_acct)
            utr_id = f"IBM_TX_{idx:08d}"

            tx_batch.append(
                (utr_id, from_hash, to_hash, amt_paise, ts_ms, channel, from_bank, OPAQUE_IBM_PROVENANCE)
            )
            total_rows += 1

            account_bank.setdefault(from_hash, from_bank)
            account_bank.setdefault(to_hash, to_bank)
            out_deg[from_hash] = out_deg.get(from_hash, 0) + 1
            in_deg[to_hash] = in_deg.get(to_hash, 0) + 1

            key = (from_hash, to_hash)
            agg = rel_agg.get(key)
            if agg is None:
                rel_agg[key] = [1, ts_ms, ts_ms, amt_paise]
            else:
                agg[0] += 1
                if ts_ms < agg[1]:
                    agg[1] = ts_ms
                if ts_ms > agg[2]:
                    agg[2] = ts_ms
                agg[3] += amt_paise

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

    rel_rows = [
        (src, dst, v[0], v[1], v[2], v[3])
        for (src, dst), v in rel_agg.items()
    ]
    profile_rows = [
        (
            acct_hash,
            bank_id,
            in_deg.get(acct_hash, 0),
            out_deg.get(acct_hash, 0),
            1 if in_deg.get(acct_hash, 0) >= supernode_in_degree_threshold else 0,
            "CLEAN",
        )
        for acct_hash, bank_id in account_bank.items()
    ]

    with conn:
        conn.executemany(
            "INSERT INTO relationship_edges VALUES (?,?,?,?,?,?)",
            rel_rows,
        )
        conn.executemany(
            "INSERT INTO node_profiles VALUES (?,?,?,?,?,?)",
            profile_rows,
        )

    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("ANALYZE;")
    return repo, total_rows


def _normalize_typology(raw_header: str) -> str:
    """Extract normalized typology token from 'BEGIN LAUNDERING ATTEMPT - <TYPOLOGY>[: ...]'."""
    after_dash = raw_header.split("-", 1)[1].strip() if "-" in raw_header else raw_header.strip()
    token = after_dash.split(":", 1)[0].strip().upper()
    return token


def parse_ibm_patterns(patterns_path: Path) -> list[PatternGroundTruth]:
    """Parse IBM Patterns.txt blocks into structured PatternGroundTruth entries."""
    patterns: list[PatternGroundTruth] = []
    current_typology: str | None = None
    current_edges: list[tuple[str, str, int, int]] = []  # (from_hash, to_hash, amt_paise, ts_ms)
    pattern_idx = 0

    def _finalize_block(typology: str, edges: list[tuple[str, str, int, int]]) -> None:
        nonlocal pattern_idx
        if not edges:
            return
        pattern_idx += 1
        edges.sort(key=lambda e: e[3])

        nodes: set[str] = set()
        in_counts: dict[str, int] = {}
        out_counts: dict[str, int] = {}
        for src, dst, _amt, _ts in edges:
            nodes.add(src)
            nodes.add(dst)
            out_counts[src] = out_counts.get(src, 0) + 1
            in_counts[dst] = in_counts.get(dst, 0) + 1

        zero_in = {n for n in nodes if in_counts.get(n, 0) == 0}
        zero_out = {n for n in nodes if out_counts.get(n, 0) == 0}

        if typology == "CYCLE":
            # In a closed cycle A -> B -> C -> A (or A -> B -> C -> A -> H):
            # the initiator is the sender of the earliest transaction.
            origin_hashes = frozenset({edges[0][0]})
            if zero_out:
                sink = next(iter(sorted(zero_out)))
                sink_edges = [e for e in edges if e[1] == sink]
                latest = max(sink_edges, key=lambda e: e[3])
                terminal_suspect = sink
                anchor_time_ms = latest[3]
                anchor_amount = latest[2]
            else:
                latest = edges[-1]
                terminal_suspect = latest[1]
                anchor_time_ms = latest[3]
                anchor_amount = latest[2]
        elif typology in ("FAN-IN", "SCATTER-GATHER"):
            origin_hashes = frozenset(zero_in) if zero_in else frozenset({edges[0][0]})
            # Gather sink is the node with maximum in-degree (preferring zero out-degree).
            sink_candidates = list(zero_out) if zero_out else list(nodes)
            terminal_suspect = max(
                sink_candidates,
                key=lambda n: (in_counts.get(n, 0), max((e[3] for e in edges if e[1] == n), default=0)),
            )
            incoming_to_sink = [e for e in edges if e[1] == terminal_suspect]
            anchor_time_ms = max(e[3] for e in incoming_to_sink)
            anchor_amount = sum(e[2] for e in incoming_to_sink)
        else:
            # FAN-OUT (or STACK/RANDOM): trace backward from latest leaf recipient to scatter root.
            origin_hashes = frozenset(zero_in) if zero_in else frozenset({edges[0][0]})
            if zero_out:
                leaf_edges = [e for e in edges if e[1] in zero_out]
                latest = max(leaf_edges, key=lambda e: e[3])
            else:
                latest = edges[-1]
            terminal_suspect = latest[1]
            anchor_time_ms = latest[3]
            anchor_amount = latest[2]

        patterns.append(
            PatternGroundTruth(
                pattern_id=pattern_idx,
                typology=typology,
                origin_hashes=origin_hashes,
                terminal_suspect_hash=terminal_suspect,
                anchor_time_ms=anchor_time_ms,
                anchor_amount_paise=max(1, anchor_amount),
                pattern_nodes=frozenset(nodes),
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
                ts_ms = parse_ibm_timestamp_ms(parts[0])
                src = hash_ibm_account(parts[1], parts[2])
                dst = hash_ibm_account(parts[3], parts[4])
                amt_paid = float(parts[7]) if parts[7].strip() else float(parts[5])
                amt_paise = max(1, int(round(amt_paid * 100.0)))
                current_edges.append((src, dst, amt_paise, ts_ms))

    return patterns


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

    # Pool of 2,400 background accounts across 12 communities + 2 mega-merchants
    bg_accounts = [(banks[i % len(banks)], f"BG{i:07X}") for i in range(2_400)]
    supernodes = [("001", "MERCH_SUPER_1"), ("002", "MERCH_SUPER_2")]

    all_rows: list[list[str]] = []

    # 1. Background supernode traffic (2 * 350 = 700 incoming edges)
    for sn_bank, sn_acct in supernodes:
        for j in range(350):
            c_bank, c_acct = bg_accounts[rng.randrange(len(bg_accounts))]
            dt = base_dt + timedelta(minutes=rng.randint(0, 14 * 24 * 60))
            amt = round(rng.uniform(15.0, 600.0), 2)
            all_rows.append(
                [fmt_ts(dt), c_bank, c_acct, sn_bank, sn_acct, f"{amt:.2f}", "US Dollar", f"{amt:.2f}", "US Dollar", "Credit Card", "0"]
            )

    # 2. Realistic recurring background commerce (31,300+ edges across recurring pairs)
    #    Create 3,500 recurring pairs with ~9 transfers each so background relationships
    #    have authentic familiarity history.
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

    # 3. Plant 40 ground-truth laundering attempts across 4 typologies
    #    (10 FAN-OUT, 10 FAN-IN, 10 SCATTER-GATHER, 10 CYCLE), plus recurring innocent
    #    distractor inflows on each terminal suspect so False-Positive Margin is tested.
    pattern_blocks: list[str] = []
    acct_counter = 0

    def new_acct(prefix: str) -> tuple[str, str]:
        nonlocal acct_counter
        acct_counter += 1
        return banks[acct_counter % len(banks)], f"{prefix}{acct_counter:06X}"

    def add_distractors(suspect: tuple[str, str], anchor_dt: datetime, base_amt: float) -> None:
        sb, sa = suspect
        # Attach 2 recurring long-standing innocent senders (sent 6x over 45+ days)
        # including one within 48h of anchor_dt so it enters the 72h lookback window.
        for d in range(2):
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
            # Place attempts in days 10..14 so recurring distractors have > 30d history
            anchor_dt = base_dt + timedelta(days=10, hours=p_idx * 8 + rng.randint(1, 5))
            block_rows: list[list[str]] = []

            if typology == "FAN-OUT":
                # Origin -> 4 mules -> 4 leaves (2-hop fan-out)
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
                    r1 = [fmt_ts(t1), origin[0], origin[1], mid[0], mid[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"]
                    r2 = [fmt_ts(t2), mid[0], mid[1], leaf[0], leaf[1], f"{amt2:.2f}", "US Dollar", f"{amt2:.2f}", "US Dollar", "Wire", "1"]
                    block_rows.extend([r1, r2])
                add_distractors(leaves[-1], anchor_dt, leg_amt)

            elif typology == "FAN-IN":
                # 4 cold sources -> 4 mules -> 1 gather sink (split-recombine fan-in)
                sink = new_acct("FI_SNK_")
                leg_amt = round(rng.uniform(2_000.0, 5_000.0), 2)
                for k in range(4):
                    src = new_acct("FI_SRC_")
                    mid = new_acct("FI_MID_")
                    t1 = anchor_dt - timedelta(minutes=28 - k * 2)
                    t2 = anchor_dt - timedelta(minutes=12 - k * 2)
                    amt_in = round(leg_amt * 1.01, 2)
                    r1 = [fmt_ts(t1), src[0], src[1], mid[0], mid[1], f"{amt_in:.2f}", "US Dollar", f"{amt_in:.2f}", "US Dollar", "Wire", "1"]
                    r2 = [fmt_ts(t2), mid[0], mid[1], sink[0], sink[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"]
                    block_rows.extend([r1, r2])
                add_distractors(sink, anchor_dt, leg_amt * 4)

            elif typology == "SCATTER-GATHER":
                # Single Origin -> 4 relays -> 1 gather sink (classic diamond)
                origin = new_acct("SG_ORG_")
                sink = new_acct("SG_SNK_")
                leg_amt = round(rng.uniform(2_500.0, 6_000.0), 2)
                for k in range(4):
                    relay = new_acct("SG_REL_")
                    t1 = anchor_dt - timedelta(minutes=24 - k * 2)
                    t2 = anchor_dt - timedelta(minutes=10 - k * 2)
                    amt2 = round(leg_amt * 0.99, 2)
                    r1 = [fmt_ts(t1), origin[0], origin[1], relay[0], relay[1], f"{leg_amt:.2f}", "US Dollar", f"{leg_amt:.2f}", "US Dollar", "Wire", "1"]
                    r2 = [fmt_ts(t2), relay[0], relay[1], sink[0], sink[1], f"{amt2:.2f}", "US Dollar", f"{amt2:.2f}", "US Dollar", "Wire", "1"]
                    block_rows.extend([r1, r2])
                add_distractors(sink, anchor_dt, leg_amt * 4)

            else:
                # CYCLE: A -> B -> C -> A -> Exit_H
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


def _ranked_predicted_origins(result: InvestigationResult) -> list[tuple[str, float]]:
    """Produce a deduplicated, confidence-ranked list of predicted origin hashes combining
    consolidated `convergent_origins` and individual `paths`."""
    best_by_origin: dict[str, float] = {}

    for co in result.convergent_origins:
        existing = best_by_origin.get(co.origin_hash)
        if existing is None or co.combined_confidence > existing:
            best_by_origin[co.origin_hash] = co.combined_confidence

    for path in result.paths:
        if not path.edges:
            continue
        origin = path.edges[0].from_hash
        existing = best_by_origin.get(origin)
        if existing is None or path.confidence > existing:
            best_by_origin[origin] = path.confidence

    return sorted(best_by_origin.items(), key=lambda kv: (-kv[1], kv[0]))


def evaluate_patterns(
    repo: SQLiteGraphRepository,
    patterns: list[PatternGroundTruth],
) -> dict[str, dict[str, float]]:
    """Run `investigate()` on every ground-truth pattern and compute metrics per typology + overall."""
    by_typology: dict[str, list[dict[str, object]]] = {}

    for gt in patterns:
        cfg = InvestigationConfig(
            suspect_hash=gt.terminal_suspect_hash,
            anchor_time_ms=gt.anchor_time_ms,
            anchor_amount_paise=gt.anchor_amount_paise,
            max_depth=5,
            beam_width=25,
        )
        res = investigate(repo, cfg)
        ranked = _ranked_predicted_origins(res)

        rank: int | None = None
        for idx, (origin_hash, _score) in enumerate(ranked, start=1):
            if origin_hash in gt.origin_hashes:
                rank = idx
                break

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
            "fp_margin": mean_true - mean_fp,
        }

    summary: dict[str, dict[str, float]] = {}
    all_records: list[dict[str, object]] = []
    for typ in sorted(by_typology.keys()):
        recs = by_typology[typ]
        summary[typ] = _aggregate(recs)
        all_records.extend(recs)
    summary["OVERALL"] = _aggregate(all_records)
    return summary


def print_evaluation_report(
    summary: dict[str, dict[str, float]],
    *,
    dataset_label: str,
    total_edges: int,
    ingest_ms: float,
) -> None:
    print("=" * 102)
    print("HEADWATER IBM AML EVALUATION REPORT")
    print("=" * 102)
    print(f"Dataset: {dataset_label} | Ingested edges: {total_edges:,} (in {ingest_ms:.1f} ms)")
    print("-" * 102)
    print(
        f"{'Typology':<18} | {'Count':>5} | {'Rec@1':>7} | {'Rec@5':>7} | "
        f"{'Rec@10':>7} | {'MRR':>6} | {'Med ms':>7} | {'P95 ms':>7} | {'FP Margin':>9}"
    )
    print("-" * 102)
    for key in [k for k in summary if k != "OVERALL"] + ["OVERALL"]:
        if key == "OVERALL":
            print("-" * 102)
        m = summary[key]
        print(
            f"{key:<18} | {int(m['count']):>5} | {m['recall_1']:>6.1%} | {m['recall_5']:>6.1%} | "
            f"{m['recall_10']:>6.1%} | {m['mrr']:>6.3f} | {m['median_ms']:>7.2f} | "
            f"{m['p95_ms']:>7.2f} | {m['fp_margin']:>+9.4f}"
        )
    print("=" * 102)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate Headwater Temporal Graph Engine on IBM AML dataset format."
    )
    parser.add_argument(
        "--synthetic-ibm-format",
        action="store_true",
        help="Generate synthetic IBM-format CSV (30k+ edges) + Patterns.txt (40 attempts) in temp dir and evaluate.",
    )
    parser.add_argument("--trans-csv", type=Path, help="Path to IBM HI-Small_Trans.csv")
    parser.add_argument("--patterns-txt", type=Path, help="Path to IBM HI-Small_Patterns.txt")
    parser.add_argument("--max-patterns", type=int, default=None, help="Optional cap on patterns evaluated")
    parser.add_argument(
        "--supernode-threshold",
        type=int,
        default=200,
        help="In-degree threshold to classify an account as a supernode (default: 200)",
    )
    args = parser.parse_args(argv)

    if not args.synthetic_ibm_format and (args.trans_csv is None or args.patterns_txt is None):
        parser.error("Specify --synthetic-ibm-format OR both --trans-csv and --patterns-txt.")

    with tempfile.TemporaryDirectory(prefix="headwater_ibm_eval_") as tmp_str:
        tmp_dir = Path(tmp_str)
        if args.synthetic_ibm_format:
            csv_path, patterns_path = generate_synthetic_ibm_dataset(tmp_dir)
            label = "Synthetic IBM AML (HI-Small Format, 40 Patterns)"
        else:
            csv_path = args.trans_csv
            patterns_path = args.patterns_txt
            label = f"IBM AML ({csv_path.name})"

        db_path = tmp_dir / "ibm_aml.sqlite"
        t_ing = time.perf_counter()
        repo, total_edges = parse_ibm_csv_to_sqlite(
            csv_path,
            db_path,
            supernode_in_degree_threshold=args.supernode_threshold,
        )
        ingest_ms = (time.perf_counter() - t_ing) * 1000.0

        with repo:
            patterns = parse_ibm_patterns(patterns_path)
            if args.max_patterns is not None:
                patterns = patterns[: args.max_patterns]
            summary = evaluate_patterns(repo, patterns)

        print_evaluation_report(
            summary,
            dataset_label=label,
            total_edges=total_edges,
            ingest_ms=ingest_ms,
        )

        overall = summary["OVERALL"]
        if overall["recall_5"] < 0.80 or overall["mrr"] < 0.70:
            print("ERROR: Evaluation metrics below quality threshold.")
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
