"""Capacity-constrained temporal flow conservation for attribution accounting."""

from __future__ import annotations

from typing import Sequence

from graph_engine.models import FlowAttributionSummary, ScoredPath


def allocate_conserved_flow(
    paths: Sequence[ScoredPath],
    anchor_amount_paise: int,
) -> FlowAttributionSummary:
    """Greedily allocate conserved flow across confidence-ranked paths without double-counting.

    Each transaction edge (`utr_id`) has a hard capacity equal to `edge.amount_paise`, and
    total attributed flow across all paths is bounded by `anchor_amount_paise`. Paths are
    processed in descending confidence order; every edge along a path is deducted by the
    path's bottleneck allocation, and 100%-saturated UTRs are recorded in `bottleneck_utrs`.
    """
    target_anchor = max(0, anchor_amount_paise)
    remaining_anchor = target_anchor

    initial_cap: dict[str, int] = {}
    remaining_cap: dict[str, int] = {}
    for path in paths:
        for edge in path.edges:
            if edge.utr_id not in remaining_cap:
                cap = max(0, edge.amount_paise)
                initial_cap[edge.utr_id] = cap
                remaining_cap[edge.utr_id] = cap

    ordered_paths = sorted(paths, key=lambda p: (-p.confidence, p.path_id))

    per_path: dict[str, int] = {}
    per_origin: dict[str, int] = {}
    bottleneck_utrs: list[str] = []
    bottleneck_seen: set[str] = set()

    for path in ordered_paths:
        if not path.edges or remaining_anchor <= 0:
            per_path[path.path_id] = 0
            continue

        edge_min = min(remaining_cap[edge.utr_id] for edge in path.edges)
        allocation = min(remaining_anchor, edge_min)
        if allocation <= 0:
            per_path[path.path_id] = 0
            continue

        remaining_anchor -= allocation
        per_path[path.path_id] = allocation

        origin_hash = path.edges[0].from_hash
        per_origin[origin_hash] = per_origin.get(origin_hash, 0) + allocation

        for edge in path.edges:
            remaining_cap[edge.utr_id] -= allocation
            if (
                initial_cap[edge.utr_id] > 0
                and remaining_cap[edge.utr_id] == 0
                and edge.utr_id not in bottleneck_seen
            ):
                bottleneck_seen.add(edge.utr_id)
                bottleneck_utrs.append(edge.utr_id)

    total_attributed = target_anchor - remaining_anchor
    unexplained = max(0, target_anchor - total_attributed)

    return FlowAttributionSummary(
        total_attributed_paise=total_attributed,
        unexplained_paise=unexplained,
        per_path_attributed_paise=per_path,
        per_origin_attributed_paise=per_origin,
        bottleneck_utrs=bottleneck_utrs,
    )
