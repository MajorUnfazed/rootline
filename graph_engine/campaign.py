"""Multi-Suspect Campaign Fusion (`investigate_campaign`) linking separate fraud complaints."""

from __future__ import annotations

import time
from typing import Sequence

from graph_engine.flow import allocate_conserved_flow
from graph_engine.models import (
    CampaignMetrics,
    CampaignResult,
    InvestigationConfig,
    InvestigationResult,
    ScoredEdge,
    ScoredPath,
    SharedOrigin,
    SharedRelay,
    SuspectSummary,
    UnifiedCampaignEdge,
)
from graph_engine.repository import GraphRepository
from graph_engine.traversal import investigate


def investigate_campaign(
    repo: GraphRepository,
    anchors: Sequence[InvestigationConfig],
    min_shared_suspects: int = 2,
) -> CampaignResult:
    """Link multiple independent suspect investigations into a unified campaign network view.

    Runs `investigate()` for every anchor in `anchors` and fuses attribution across suspects
    (excluding supernodes) to surface:
    - `shared_origins`: upstream origins feeding >= `min_shared_suspects` distinct suspects
    - `shared_relays`: intermediate mule operators shared across >= `min_shared_suspects` suspects
    - `unified_edges`: deduplicated campaign edges annotated with contributing suspects
    - `campaign_metrics`: aggregate runtime, graph footprint, and per-suspect rollups
    """
    if min_shared_suspects < 1:
        raise ValueError("min_shared_suspects must be at least 1")

    t_start = time.perf_counter()

    per_suspect_results: dict[str, InvestigationResult] = {}
    suspect_order: list[str] = []
    all_stopped_supernodes: set[str] = set()
    per_suspect_summaries: list[SuspectSummary] = []

    total_nodes_expanded = 0
    total_edges_scanned = 0

    for cfg in anchors:
        result = investigate(repo, cfg)
        suspect = cfg.suspect_hash
        per_suspect_results[suspect] = result
        if suspect not in suspect_order:
            suspect_order.append(suspect)

        all_stopped_supernodes.update(result.stopped_supernodes)
        total_nodes_expanded += result.metrics.nodes_expanded
        total_edges_scanned += result.metrics.edges_scanned

        top_conf = result.paths[0].confidence if result.paths else 0.0
        attributed = (
            result.flow_summary.total_attributed_paise
            if result.flow_summary is not None
            else 0
        )
        per_suspect_summaries.append(
            SuspectSummary(
                suspect_hash=suspect,
                anchor_amount_paise=cfg.anchor_amount_paise,
                paths_found=len(result.paths),
                top_confidence=top_conf,
                attributed_paise=attributed,
                elapsed_ms=result.metrics.elapsed_ms,
            )
        )

    # ------------------------------------------------------------------
    # Build unified edge graph + origin/relay cross-suspect indices
    # ------------------------------------------------------------------
    edge_map: dict[str, ScoredEdge] = {}
    edge_suspects: dict[str, set[str]] = {}
    edge_max_score: dict[str, float] = {}

    # Origin index: origin_hash -> tracking structures
    origin_suspects: dict[str, set[str]] = {}
    origin_bank: dict[str, str] = {}
    origin_confs: dict[str, list[float]] = {}
    origin_path_refs: dict[str, list[tuple[str, str]]] = {}
    origin_attributed_by_suspect: dict[str, dict[str, int]] = {}
    origin_paths_by_suspect: dict[str, dict[str, list[ScoredPath]]] = {}

    # Relay index: relay_hash -> tracking structures
    relay_suspects: dict[str, set[str]] = {}
    relay_confs: dict[str, list[float]] = {}
    relay_out_utrs: dict[str, dict[str, int]] = {}

    all_nodes: set[str] = set(suspect_order)

    for suspect_hash, result in per_suspect_results.items():
        flow_by_origin = (
            result.flow_summary.per_origin_attributed_paise
            if result.flow_summary is not None
            else {}
        )

        for path in result.paths:
            if not path.edges:
                continue

            # Record unified edges across all paths
            for edge in path.edges:
                all_nodes.add(edge.from_hash)
                all_nodes.add(edge.to_hash)
                if edge.utr_id not in edge_map:
                    edge_map[edge.utr_id] = edge
                    edge_suspects[edge.utr_id] = set()
                    edge_max_score[edge.utr_id] = edge.hop_score
                else:
                    if edge.hop_score > edge_max_score[edge.utr_id]:
                        edge_max_score[edge.utr_id] = edge.hop_score
                edge_suspects[edge.utr_id].add(suspect_hash)

            # Skip supernode-halted paths when attributing campaign origins/relays
            if "SUPERNODE_HALT" in path.flags:
                continue

            origin_edge = path.edges[0]
            origin_hash = origin_edge.from_hash
            if origin_hash not in all_stopped_supernodes:
                origin_suspects.setdefault(origin_hash, set()).add(suspect_hash)
                origin_bank.setdefault(origin_hash, origin_edge.origin_bank_id)
                origin_confs.setdefault(origin_hash, []).append(path.confidence)
                origin_path_refs.setdefault(origin_hash, []).append(
                    (suspect_hash, path.path_id)
                )
                origin_attributed_by_suspect.setdefault(origin_hash, {})[suspect_hash] = (
                    flow_by_origin.get(origin_hash, 0)
                )
                origin_paths_by_suspect.setdefault(origin_hash, {}).setdefault(
                    suspect_hash, []
                ).append(path)

            # Intermediate relays sit strictly between origin and suspect
            if len(path.edges) >= 2:
                seen_relays_in_path: set[str] = set()
                for idx, edge in enumerate(path.edges[:-1]):
                    relay_node = edge.to_hash
                    if relay_node in all_stopped_supernodes:
                        continue
                    relay_suspects.setdefault(relay_node, set()).add(suspect_hash)
                    if relay_node not in seen_relays_in_path:
                        seen_relays_in_path.add(relay_node)
                        relay_confs.setdefault(relay_node, []).append(path.confidence)
                    next_edge = path.edges[idx + 1]
                    relay_out_utrs.setdefault(relay_node, {})[next_edge.utr_id] = (
                        next_edge.amount_paise
                    )

    # Construct and rank shared origins
    shared_origins: list[SharedOrigin] = []
    for origin_hash, suspects in origin_suspects.items():
        if len(suspects) < min_shared_suspects:
            continue
        confs = origin_confs[origin_hash]
        mean_conf = sum(confs) / len(confs) if confs else 0.0
        combined_attr = sum(origin_attributed_by_suspect.get(origin_hash, {}).values())

        # Indicative volume: sum across linked suspects of each suspect's conserved
        # bottleneck flow originating from `origin_hash` (capped per suspect at
        # anchor_amount_paise), so valid origins on P2..Pn remain visible even when P1
        # saturates global conserved flow.
        indicative_vol = 0
        for s_hash, s_paths in origin_paths_by_suspect.get(origin_hash, {}).items():
            s_anchor = per_suspect_results[s_hash].anchor_amount_paise
            indicative_vol += allocate_conserved_flow(s_paths, s_anchor).total_attributed_paise

        shared_origins.append(
            SharedOrigin(
                origin_hash=origin_hash,
                origin_bank_id=origin_bank[origin_hash],
                suspect_hashes=tuple(sorted(suspects)),
                suspect_count=len(suspects),
                combined_attributed_paise=combined_attr,
                indicative_volume_paise=indicative_vol,
                mean_confidence=mean_conf,
                path_refs=tuple(sorted(origin_path_refs[origin_hash])),
            )
        )

    shared_origins.sort(
        key=lambda o: (
            -o.suspect_count,
            -o.indicative_volume_paise,
            -o.mean_confidence,
            o.origin_hash,
        )
    )

    # Construct and rank shared intermediate relays
    shared_relays: list[SharedRelay] = []
    for relay_hash, suspects in relay_suspects.items():
        if len(suspects) < min_shared_suspects:
            continue
        confs = relay_confs[relay_hash]
        mean_conf = sum(confs) / len(confs) if confs else 0.0
        pass_through = sum(relay_out_utrs.get(relay_hash, {}).values())
        shared_relays.append(
            SharedRelay(
                relay_hash=relay_hash,
                suspect_hashes=tuple(sorted(suspects)),
                suspect_count=len(suspects),
                total_pass_through_paise=pass_through,
                mean_confidence=mean_conf,
            )
        )

    shared_relays.sort(
        key=lambda r: (
            -r.suspect_count,
            -r.total_pass_through_paise,
            -r.mean_confidence,
            r.relay_hash,
        )
    )

    # Build deduplicated unified edge list sorted chronologically
    unified_edges = [
        UnifiedCampaignEdge(
            utr_id=edge.utr_id,
            from_hash=edge.from_hash,
            to_hash=edge.to_hash,
            amount_paise=edge.amount_paise,
            timestamp_ms=edge.timestamp_ms,
            channel=edge.channel,
            origin_bank_id=edge.origin_bank_id,
            provenance_locked=edge.provenance_locked,
            suspect_hashes=tuple(sorted(edge_suspects[utr_id])),
            max_hop_score=edge_max_score[utr_id],
        )
        for utr_id, edge in edge_map.items()
    ]
    unified_edges.sort(key=lambda e: (e.timestamp_ms, e.utr_id))

    total_elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    campaign_metrics = CampaignMetrics(
        total_elapsed_ms=total_elapsed_ms,
        suspects_investigated=len(per_suspect_results),
        total_unique_nodes=len(all_nodes),
        total_unique_edges=len(unified_edges),
        total_nodes_expanded=total_nodes_expanded,
        total_edges_scanned=total_edges_scanned,
        per_suspect_summaries=per_suspect_summaries,
    )

    return CampaignResult(
        suspect_hashes=suspect_order,
        per_suspect_results=per_suspect_results,
        shared_origins=shared_origins,
        shared_relays=shared_relays,
        unified_edges=unified_edges,
        stopped_supernodes=sorted(all_stopped_supernodes),
        campaign_metrics=campaign_metrics,
    )
