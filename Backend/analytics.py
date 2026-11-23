from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any

from graph_engine import scoring as ge_scoring
from graph_engine.models import InvestigationResult, RelationshipEdge
from graph_engine.repository import SQLiteGraphRepository

DEFAULT_SIBLING_WINDOW_MS = 30 * 60 * 1000  # 30 minutes

UNMASKED_BRANCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS unmasked_provenance_cache (
    utr_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    origin_bank_id TEXT NOT NULL,
    home_branch_code TEXT NOT NULL,
    branch_district TEXT NOT NULL,
    initiation_point_id TEXT NOT NULL,
    initiation_district TEXT NOT NULL,
    account_age_days INTEGER NOT NULL,
    amount_paise INTEGER NOT NULL,
    unmasked_at_ms INTEGER NOT NULL
);
"""


def _compute_cold_edge_score(rel: RelationshipEdge | None) -> float:
    """Compute cold-edge score via graph_engine.scoring with safe fallback."""
    scorer = getattr(ge_scoring, "score_cold_edge", None)
    if callable(scorer):
        try:
            return float(scorer(rel))
        except TypeError:
            pass
    if rel is None or rel.tx_count <= 1:
        return 1.0
    if rel.tx_count == 2:
        return 0.5
    return 0.0


def find_hidden_siblings(
    repo: SQLiteGraphRepository,
    result: InvestigationResult,
    window_ms: int = DEFAULT_SIBLING_WINDOW_MS,
) -> list[dict[str, Any]]:
    """Discover co-conspirator payouts (e.g. K1) branching off intermediate mule relays."""
    path_nodes: set[str] = {result.suspect_hash}
    relay_timestamps: dict[str, list[int]] = {}

    for path in result.paths:
        for idx, edge in enumerate(path.edges):
            path_nodes.add(edge.from_hash)
            path_nodes.add(edge.to_hash)
            if edge.to_hash != result.suspect_hash:
                relay_timestamps.setdefault(edge.to_hash, []).append(edge.timestamp_ms)
            if idx > 0 and edge.from_hash != result.suspect_hash:
                relay_timestamps.setdefault(edge.from_hash, []).append(edge.timestamp_ms)

    seen_leads: set[tuple[str, str, str]] = set()
    leads: list[dict[str, Any]] = []

    for relay_hash, timestamps in relay_timestamps.items():
        relay_profile = repo.get_node_profile(relay_hash)
        if relay_profile is not None and relay_profile.is_supernode:
            continue

        for edge_ts in sorted(set(timestamps)):
            outgoing = repo.get_outgoing_edges(relay_hash, edge_ts, edge_ts + window_ms)
            for out_edge in outgoing:
                candidate_hash = out_edge.to_hash
                if candidate_hash in path_nodes:
                    continue

                cand_profile = repo.get_node_profile(candidate_hash)
                if cand_profile is not None and cand_profile.is_supernode:
                    continue

                rel = repo.get_relationship(relay_hash, candidate_hash)
                tx_count = rel.tx_count if rel is not None else 1
                if tx_count > 2:
                    continue

                lead_key = (relay_hash, candidate_hash, out_edge.utr_id)
                if lead_key in seen_leads:
                    continue
                seen_leads.add(lead_key)

                cold_score = round(_compute_cold_edge_score(rel), 4)
                leads.append(
                    {
                        "middleman_hash": relay_hash,
                        "sibling_hash": candidate_hash,
                        "utr_id": out_edge.utr_id,
                        "amount_paise": out_edge.amount_paise,
                        "timestamp_ms": out_edge.timestamp_ms,
                        "delta_ms": out_edge.timestamp_ms - edge_ts,
                        "channel": out_edge.channel,
                        "origin_bank_id": out_edge.origin_bank_id,
                        "cold_edge_score": cold_score,
                    }
                )

    leads.sort(
        key=lambda item: (
            -item["cold_edge_score"],
            -item["amount_paise"],
            item["delta_ms"],
            item["utr_id"],
        )
    )
    return leads


def compute_path_velocity(path_dict: dict[str, Any]) -> dict[str, Any]:
    """Compute hop-to-hop fund movement velocity for a traced path."""
    edges = path_dict.get("edges", [])
    if not edges:
        return {
            "is_rapid_relay": False,
            "velocity_paise_per_min": 0.0,
            "span_minutes": 0.0,
        }

    timestamps = [int(e["timestamp_ms"]) for e in edges]
    amounts = [int(e["amount_paise"]) for e in edges]
    span_ms = max(timestamps) - min(timestamps)
    span_minutes = max(span_ms / 60_000.0, 1.0)
    velocity = round(sum(amounts) / span_minutes, 2)
    return {
        "is_rapid_relay": span_minutes <= 60.0,
        "velocity_paise_per_min": velocity,
        "span_minutes": round(span_minutes, 2),
    }


class UnmaskedBranchStore:
    """Privacy-preserving Hot Bank Branch aggregator over authorized Break-Glass disclosures."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: threading.RLock | None = None,
    ) -> None:
        self._conn = connection
        self._lock = lock if lock is not None else threading.RLock()
        with self._lock:
            self._conn.executescript(UNMASKED_BRANCH_SCHEMA_SQL)

    def clear(self) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute("DELETE FROM unmasked_provenance_cache")

    def record_unmasked(
        self,
        *,
        utr_id: str,
        case_id: str,
        origin_bank_id: str,
        amount_paise: int,
        provenance: dict[str, Any],
        unmasked_at_ms: int | None = None,
    ) -> None:
        ts = unmasked_at_ms if unmasked_at_ms is not None else int(time.time() * 1000)
        home_branch_code = str(provenance.get("home_branch_code", "UNKNOWN"))
        branch_district = str(provenance.get("branch_district", "UNKNOWN"))
        initiation_point_id = str(provenance.get("initiation_point_id", "UNKNOWN"))
        initiation_district = str(provenance.get("initiation_district", "UNKNOWN"))
        account_age_days = int(provenance.get("account_age_days", 0))

        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO unmasked_provenance_cache (
                        utr_id, case_id, origin_bank_id, home_branch_code,
                        branch_district, initiation_point_id, initiation_district,
                        account_age_days, amount_paise, unmasked_at_ms
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(utr_id) DO UPDATE SET
                        case_id = excluded.case_id,
                        origin_bank_id = excluded.origin_bank_id,
                        home_branch_code = excluded.home_branch_code,
                        branch_district = excluded.branch_district,
                        initiation_point_id = excluded.initiation_point_id,
                        initiation_district = excluded.initiation_district,
                        account_age_days = excluded.account_age_days,
                        amount_paise = excluded.amount_paise,
                        unmasked_at_ms = excluded.unmasked_at_ms
                    """,
                    (
                        utr_id,
                        case_id,
                        origin_bank_id,
                        home_branch_code,
                        branch_district,
                        initiation_point_id,
                        initiation_district,
                        account_age_days,
                        amount_paise,
                        ts,
                    ),
                )

    def compute_hot_branches(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    home_branch_code,
                    origin_bank_id,
                    branch_district,
                    COUNT(*) AS flagged_utr_count,
                    COUNT(DISTINCT case_id) AS distinct_case_count,
                    SUM(amount_paise) AS total_flagged_paise,
                    AVG(account_age_days) AS avg_account_age_days,
                    SUM(
                        CASE
                            WHEN branch_district != 'UNKNOWN'
                             AND initiation_district != 'UNKNOWN'
                             AND branch_district != initiation_district
                            THEN 1 ELSE 0
                        END
                    ) AS district_mismatch_count
                FROM unmasked_provenance_cache
                GROUP BY home_branch_code, origin_bank_id, branch_district
                """
            ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            (
                home_branch_code,
                origin_bank_id,
                branch_district,
                flagged_utr_count,
                distinct_case_count,
                total_flagged_paise,
                avg_age,
                mismatch_count,
            ) = row

            flagged_utr_count = int(flagged_utr_count)
            distinct_case_count = int(distinct_case_count)
            total_flagged_paise = int(total_flagged_paise or 0)
            avg_age_days = round(float(avg_age or 0.0), 2)
            mismatch_count = int(mismatch_count or 0)
            mismatch_rate = round(
                mismatch_count / flagged_utr_count if flagged_utr_count > 0 else 0.0,
                4,
            )

            count_score = min(flagged_utr_count / 5.0, 1.0) * 0.40
            case_score = min(distinct_case_count / 2.0, 1.0) * 0.20
            age_factor = max(0.0, min(1.0, (30.0 - avg_age_days) / 30.0)) * 0.25
            geo_score = mismatch_rate * 0.15
            risk_score = round(
                min(1.0, count_score + case_score + age_factor + geo_score), 4
            )

            results.append(
                {
                    "home_branch_code": home_branch_code,
                    "origin_bank_id": origin_bank_id,
                    "branch_district": branch_district,
                    "flagged_utr_count": flagged_utr_count,
                    "distinct_case_count": distinct_case_count,
                    "total_flagged_paise": total_flagged_paise,
                    "avg_account_age_days": avg_age_days,
                    "district_mismatch_count": mismatch_count,
                    "district_mismatch_rate": mismatch_rate,
                    "risk_score": risk_score,
                }
            )

        results.sort(
            key=lambda b: (
                -b["risk_score"],
                -b["flagged_utr_count"],
                -b["total_flagged_paise"],
                b["home_branch_code"],
            )
        )
        return results
