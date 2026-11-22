"""Zero-dependency CLI for Headwater Temporal Graph Engine (`python -m graph_engine.cli`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from graph_engine.campaign import investigate_campaign
from graph_engine.export import format_ascii_report, to_dot, to_mermaid
from graph_engine.forward import trace_between, trace_forward
from graph_engine.models import (
    ForwardTraceConfig,
    InvestigationConfig,
    NodeProfile,
    RelationshipEdge,
    TransactionEdge,
)
from graph_engine.repository import SQLiteGraphRepository
from graph_engine.traversal import investigate

_DEMO_ANCHOR_MS = 1_795_332_000_000
_MS_MIN = 60_000
_OPAQUE = b"\xde\xad\xbe\xefdemo-sealed-provenance"


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _render_output(result, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(result.to_dict(), indent=2)
    if fmt == "mermaid":
        return to_mermaid(result)
    if fmt == "dot":
        return to_dot(result)
    return format_ascii_report(result)


def _run_demo() -> int:
    """Run an in-memory multi-suspect demo showcasing reverse trace, campaign fusion,
    diamond convergence, supernode cutoff, forward ATM cash-out, and Mermaid export."""
    repo = SQLiteGraphRepository(":memory:")
    t = _DEMO_ANCHOR_MS

    def add_cold(
        utr: str,
        src: str,
        dst: str,
        amt: int,
        ts: int,
        channel: str = "IMPS",
        bank: str = "BANK_A",
    ) -> None:
        repo.insert_transaction(
            TransactionEdge(
                utr_id=utr,
                from_hash=src,
                to_hash=dst,
                amount_paise=amt,
                timestamp_ms=ts,
                channel=channel,
                origin_bank_id=bank,
                encrypted_provenance=_OPAQUE,
            )
        )
        repo.upsert_relationship(
            RelationshipEdge(
                from_hash=src,
                to_hash=dst,
                tx_count=1,
                first_seen_ms=ts,
                last_seen_ms=ts,
                total_volume_paise=amt,
            )
        )

    with repo:
        # Supernode mega-merchant
        repo.upsert_node_profile(
            NodeProfile("mega_merchant_pay", "BANK_M", 950, 420, True, "CLEAN")
        )
        # 1. Shared mastermind scatter-gather diamond into suspect_h1 (3 * ₹33,000 -> ₹99,000)
        for i, relay in enumerate(("mule_relay_1", "mule_relay_2", "mule_relay_3"), start=1):
            add_cold(
                f"UTR_SCATTER_{i}",
                "mastermind_br42",
                relay,
                3_350_000,
                t - (20 + i) * _MS_MIN,
                "IMPS",
                "BANK_ORIGIN",
            )
            add_cold(
                f"UTR_GATHER_H1_{i}",
                relay,
                "suspect_h1",
                3_300_000,
                t - (5 + i) * _MS_MIN,
                "IMPS",
                f"BANK_R{i}",
            )

        # Supernode refund trap on suspect_h1 (halted immediately; unrelated ₹15,000 refund)
        add_cold(
            "UTR_SN_REFUND",
            "mega_merchant_pay",
            "suspect_h1",
            1_500_000,
            t - 2 * _MS_MIN,
            "UPI",
            "BANK_M",
        )

        # 2. Second complaint suspect_h2 funded by the SAME mastermind via shared mule_relay_2
        add_cold(
            "UTR_SCATTER_H2",
            "mastermind_br42",
            "mule_relay_2",
            5_050_000,
            t - 18 * _MS_MIN,
            "IMPS",
            "BANK_ORIGIN",
        )
        add_cold(
            "UTR_RELAY_H2",
            "mule_relay_2",
            "suspect_h2",
            5_000_000,
            t - 4 * _MS_MIN,
            "IMPS",
            "BANK_R2",
        )

        # 3. Forward cash-out trail from suspect_h1 -> cashout_mule -> atm_terminal_09
        add_cold(
            "UTR_FWD_1",
            "suspect_h1",
            "cashout_mule_9",
            9_800_000,
            t + 4 * _MS_MIN,
            "IMPS",
            "BANK_H1",
        )
        add_cold(
            "UTR_FWD_ATM",
            "cashout_mule_9",
            "atm_terminal_09",
            9_750_000,
            t + 9 * _MS_MIN,
            "ATM_OUT",
            "BANK_ATM",
        )

        cfg_h1 = InvestigationConfig("suspect_h1", t, 9_900_000, max_depth=5)
        cfg_h2 = InvestigationConfig("suspect_h2", t, 5_000_000, max_depth=5)

        inv_h1 = investigate(repo, cfg_h1)
        campaign = investigate_campaign(repo, [cfg_h1, cfg_h2], min_shared_suspects=2)
        fwd = trace_forward(
            repo,
            ForwardTraceConfig("suspect_h1", t, 9_900_000, max_depth=4),
        )

    print(format_ascii_report(inv_h1))
    print()
    print(format_ascii_report(campaign))
    print()
    print(format_ascii_report(fwd))
    print()
    print("--- MERMAID CAMPAIGN GRAPH ---")
    print(to_mermaid(campaign))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m graph_engine.cli",
        description="Headwater Temporal Graph Engine CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # investigate
    p_inv = sub.add_parser("investigate", help="Run reverse temporal beam search from a suspect")
    p_inv.add_argument("--db", required=True, type=Path, help="Path to SQLite database")
    p_inv.add_argument("--suspect", required=True, help="Suspect account hash")
    p_inv.add_argument("--time", required=True, type=int, help="Anchor timestamp (epoch ms)")
    p_inv.add_argument("--amount", required=True, type=int, help="Anchor amount (paise)")
    p_inv.add_argument("--depth", type=int, default=5, help="Max hop depth (default: 5)")
    p_inv.add_argument("--beam", type=int, default=25, help="Beam width (default: 25)")
    p_inv.add_argument(
        "--format",
        choices=("ascii", "json", "mermaid", "dot"),
        default="ascii",
        help="Output format (default: ascii)",
    )

    # forward
    p_fwd = sub.add_parser("forward", help="Run forward contagion tracing from a source account")
    p_fwd.add_argument("--db", required=True, type=Path, help="Path to SQLite database")
    p_fwd.add_argument("--source", required=True, help="Source account hash")
    p_fwd.add_argument("--time", required=True, type=int, help="Anchor timestamp (epoch ms)")
    p_fwd.add_argument("--amount", required=True, type=int, help="Anchor amount (paise)")
    p_fwd.add_argument("--depth", type=int, default=5, help="Max hop depth (default: 5)")
    p_fwd.add_argument("--beam", type=int, default=25, help="Beam width (default: 25)")
    p_fwd.add_argument(
        "--format",
        choices=("ascii", "json", "mermaid", "dot"),
        default="ascii",
        help="Output format (default: ascii)",
    )

    # bridge
    p_br = sub.add_parser(
        "bridge",
        help="Run bidirectional meet-in-the-middle bridge search between two accounts",
    )
    p_br.add_argument("--db", required=True, type=Path, help="Path to SQLite database")
    p_br.add_argument("--source", required=True, help="Upstream source account hash")
    p_br.add_argument("--target", required=True, help="Downstream target account hash")
    p_br.add_argument("--start", required=True, type=int, help="Window start timestamp (epoch ms)")
    p_br.add_argument("--end", required=True, type=int, help="Window end timestamp (epoch ms)")
    p_br.add_argument("--amount", required=True, type=int, help="Target amount (paise)")
    p_br.add_argument("--depth", type=int, default=6, help="Max bridge hop depth (default: 6)")
    p_br.add_argument("--beam", type=int, default=25, help="Beam width per direction (default: 25)")
    p_br.add_argument(
        "--format",
        choices=("ascii", "json"),
        default="ascii",
        help="Output format (default: ascii)",
    )

    # demo
    sub.add_parser(
        "demo",
        help="Run an in-memory multi-suspect fraud demo with ASCII report and Mermaid export",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        return _run_demo()

    if args.command == "investigate":
        with SQLiteGraphRepository(args.db, init_schema=False) as repo:
            cfg = InvestigationConfig(
                suspect_hash=args.suspect,
                anchor_time_ms=args.time,
                anchor_amount_paise=args.amount,
                max_depth=args.depth,
                beam_width=args.beam,
            )
            result = investigate(repo, cfg)
        print(_render_output(result, args.format))
        return 0

    if args.command == "forward":
        with SQLiteGraphRepository(args.db, init_schema=False) as repo:
            cfg = ForwardTraceConfig(
                source_hash=args.source,
                anchor_time_ms=args.time,
                anchor_amount_paise=args.amount,
                max_depth=args.depth,
                beam_width=args.beam,
            )
            result = trace_forward(repo, cfg)
        print(_render_output(result, args.format))
        return 0

    if args.command == "bridge":
        with SQLiteGraphRepository(args.db, init_schema=False) as repo:
            result = trace_between(
                repo,
                source_hash=args.source,
                target_hash=args.target,
                start_time_ms=args.start,
                end_time_ms=args.end,
                amount_paise=args.amount,
                max_depth=args.depth,
                beam_width=args.beam,
            )
        print(_render_output(result, args.format))
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
