"""
Day 5 Deliverable: Sibling Accomplice (K) & Hot Branch Analytics (Member 3)
Analyzes Member 2's `InvestigationResult` paths + `GraphRepository` node profiles.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from graph_engine.models import InvestigationResult, ScoredPath
from graph_engine.repository import GraphRepository


def detect_sibling_accomplices(
    result: InvestigationResult,
    k_threshold: int = 2,
) -> list[dict[str, Any]]:
    """
    Finds accounts (excluding the suspect itself) that appear across >= `k_threshold`
    distinct traced paths or share >= `k_threshold` common upstream funding hubs.
    """
    suspect = result.suspect_hash
    node_paths: dict[str, set[str]] = defaultdict(set)
    node_hubs: dict[str, set[str]] = defaultdict(set)
    node_volume_paise: dict[str, int] = defaultdict(int)

    for path in result.paths:
        for edge in path.edges:
            # Track intermediate/upstream accounts involved in the traced paths
            for account, hub in ((edge.from_hash, edge.to_hash), (edge.to_hash, edge.from_hash)):
                if account == suspect:
                    continue
                node_paths[account].add(path.path_id)
                node_hubs[account].add(hub)
                node_volume_paise[account] += edge.amount_paise

    accomplices: list[dict[str, Any]] = []
    for account_hash, paths_seen in node_paths.items():
        shared_hubs_k = max(len(paths_seen), len(node_hubs[account_hash]))
        if shared_hubs_k >= k_threshold:
            accomplices.append(
                {
                    "account_hash": account_hash,
                    "shared_hubs_k": shared_hubs_k,
                    "path_ids": sorted(paths_seen),
                    "total_traced_volume_paise": node_volume_paise[account_hash],
                }
            )

    # Rank highest accomplice overlap (K) first
    accomplices.sort(key=lambda x: (-x["shared_hubs_k"], -x["total_traced_volume_paise"]))
    return accomplices


def analyze_hot_branches(
    result: InvestigationResult,
    repo: GraphRepository | None = None,
    hot_velocity_paise_per_min: float = 500_000.0,  # Rs 5,000/min default threshold
) -> list[dict[str, Any]]:
    """
    Evaluates every `ScoredPath` in `InvestigationResult` for:
    1. Transfer velocity (amount moved per minute across hops)
    2. Presence of WATCHLIST / FLAGGED_MULE nodes from `repo.get_node_profile`
    3. Combined `heat_score` and boolean `is_hot_branch` flag
    """
    enriched_paths: list[dict[str, Any]] = []

    for path in result.paths:
        base_dict = path.to_dict()

        if not path.edges:
            base_dict.update(
                {
                    "is_hot_branch": False,
                    "heat_score": 0.0,
                    "velocity_paise_per_min": 0.0,
                    "flagged_nodes_on_path": [],
                }
            )
            enriched_paths.append(base_dict)
            continue

        # 1. Compute time span & velocity
        timestamps = [e.timestamp_ms for e in path.edges]
        duration_ms = max(max(timestamps) - min(timestamps), 60_000)  # floor at 1 min
        duration_min = duration_ms / 60_000.0
        terminal_amount = path.edges[-1].amount_paise
        velocity_paise_per_min = terminal_amount / duration_min

        # 2. Check node profiles in repository for WATCHLIST / FLAGGED_MULE accounts
        flagged_nodes: list[str] = []
        if repo is not None:
            unique_nodes = {e.from_hash for e in path.edges} | {e.to_hash for e in path.edges}
            for acc in sorted(unique_nodes):
                profile = repo.get_node_profile(acc)
                if profile and profile.status in {"WATCHLIST", "FLAGGED_MULE"}:
                    flagged_nodes.append(f"{acc}:{profile.status}")

        # 3. Compute normalized heat_score (0.0 to 1.0)
        velocity_factor = min(velocity_paise_per_min / hot_velocity_paise_per_min, 1.0)
        mule_bonus = 0.25 if flagged_nodes else 0.0
        heat_score = round(min(0.6 * velocity_factor + 0.4 * path.confidence + mule_bonus, 1.0), 4)

        is_hot = (
            velocity_paise_per_min >= hot_velocity_paise_per_min
            or bool(flagged_nodes)
            or heat_score >= 0.75
        )

        base_dict.update(
            {
                "is_hot_branch": is_hot,
                "heat_score": heat_score,
                "velocity_paise_per_min": round(velocity_paise_per_min, 2),
                "flagged_nodes_on_path": flagged_nodes,
            }
        )
        enriched_paths.append(base_dict)

    return enriched_paths


def enrich_investigation_result(
    result: InvestigationResult,
    repo: GraphRepository | None = None,
    accomplice_k_threshold: int = 2,
) -> dict[str, Any]:
    """
    Combines Member 2's `InvestigationResult` with Member 3's Hot Branch &
    Sibling Accomplice (K) intelligence into the final API response dict.
    """
    payload = result.to_dict()
    payload["paths"] = analyze_hot_branches(result, repo=repo)
    payload["sibling_accomplices"] = detect_sibling_accomplices(
        result, k_threshold=accomplice_k_threshold
    )
    return payload


# =====================================================================
# Quick Self-Test (Run `python analytics.py` to verify)
# =====================================================================
if __name__ == "__main__":
    from graph_engine.models import ScoreBreakdown, ScoredEdge

    # Build a mock InvestigationResult matching Member 2's exact dataclasses
    edge_p1_a = ScoredEdge(
        utr_id="UTR1",
        from_hash="MULE_HUB_01",
        to_hash="ACCOMPLICE_X",
        amount_paise=4_000_000,
        timestamp_ms=1_700_000_000_000,
        channel="IMPS",
        origin_bank_id="BANK_A",
        provenance_locked=True,
        hop_score=0.90,
        score_breakdown=ScoreBreakdown(0.92, 0.90, 0.88),
    )
    edge_p1_b = ScoredEdge(
        utr_id="UTR2",
        from_hash="ACCOMPLICE_X",
        to_hash="SUSPECT_999",
        amount_paise=3_900_000,
        timestamp_ms=1_700_000_120_000,  # 2 minutes later (very fast!)
        channel="UPI",
        origin_bank_id="BANK_B",
        provenance_locked=True,
        hop_score=0.94,
        score_breakdown=ScoreBreakdown(0.96, 0.95, 0.91),
    )
    edge_p2_a = ScoredEdge(
        utr_id="UTR3",
        from_hash="MULE_HUB_02",
        to_hash="ACCOMPLICE_X",
        amount_paise=2_500_000,
        timestamp_ms=1_700_000_180_000,
        channel="NEFT",
        origin_bank_id="BANK_C",
        provenance_locked=True,
        hop_score=0.85,
        score_breakdown=ScoreBreakdown(0.85, 0.85, 0.85),
    )

    mock_result = InvestigationResult(
        suspect_hash="SUSPECT_999",
        anchor_time_ms=1_700_000_200_000,
        anchor_amount_paise=3_900_000,
        paths=[
            ScoredPath("PATH_1", 0.92, ["RAPID_HOP"], [edge_p1_a, edge_p1_b]),
            ScoredPath("PATH_2", 0.85, [], [edge_p2_a]),
        ],
    )

    enriched = enrich_investigation_result(mock_result, accomplice_k_threshold=2)
    print("Hot Branch Path 1:", enriched["paths"][0]["is_hot_branch"], "Heat:", enriched["paths"][0]["heat_score"])
    print("Sibling Accomplices (K>=2):", enriched["sibling_accomplices"])