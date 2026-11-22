"""Reverse Temporal Beam Search engine with structural anomaly guards."""

from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass

from graph_engine.models import (
    CASH_BREAK_CHANNELS,
    CycleDetection,
    InvestigationConfig,
    InvestigationMetrics,
    InvestigationResult,
    NodeProfile,
    RelationshipEdge,
    ScoredEdge,
    ScoredPath,
    TransactionEdge,
)
from graph_engine.repository import GraphRepository
from graph_engine.scoring import (
    compute_cold_edge_score,
    compute_path_confidence,
    detect_split_recombine,
    score_hop,
)

_EPSILON: float = 1e-6
_COLD_CHAIN_EDGE_THRESHOLD: float = 0.85
_SUPERNODE_HALT_FACTOR: float = 0.65


@dataclass(slots=True)
class _BeamState:
    """Internal search frontier state representing a partial reverse path."""

    current_node: str
    last_tx_time_ms: int
    target_amount_paise: int
    depth: int
    edges_rev: tuple[ScoredEdge, ...]
    visited_utrs: frozenset[str]
    path_nodes: frozenset[str]
    flags: frozenset[str]
    log_hop_sum: float
    confidence: float


def _extract_cycle(
    state: _BeamState,
    closing_edge: TransactionEdge,
) -> CycleDetection:
    """Extract chronological cycle nodes, UTRs, and total duration when `closing_edge.from_hash`
    re-enters `state.path_nodes`."""
    target_node = closing_edge.from_hash

    if target_node == state.current_node:
        # Direct self-loop: A -> A
        return CycleDetection(
            cycle_nodes=(target_node, target_node),
            utr_ids=(closing_edge.utr_id,),
            duration_ms=0,
            closing_utr_id=closing_edge.utr_id,
        )

    # Locate the earliest edge in the loop whose to_hash == target_node.
    # edges_rev is ordered suspect-side (index 0) -> current_node-side (index -1).
    match_idx = -1
    for idx in range(len(state.edges_rev) - 1, -1, -1):
        if state.edges_rev[idx].to_hash == target_node:
            match_idx = idx
            break

    # Chronological cycle order starts at closing_edge (target_node -> current_node)
    # and walks forward along the previously discovered reverse edges back to target_node.
    cycle_utrs: list[str] = [closing_edge.utr_id]
    cycle_nodes: list[str] = [closing_edge.from_hash, closing_edge.to_hash]
    timestamps: list[int] = [closing_edge.timestamp_ms]

    if match_idx >= 0:
        for idx in range(len(state.edges_rev) - 1, match_idx - 1, -1):
            hop = state.edges_rev[idx]
            cycle_utrs.append(hop.utr_id)
            cycle_nodes.append(hop.to_hash)
            timestamps.append(hop.timestamp_ms)

    duration_ms = max(timestamps) - min(timestamps) if timestamps else 0
    return CycleDetection(
        cycle_nodes=tuple(cycle_nodes),
        utr_ids=tuple(cycle_utrs),
        duration_ms=duration_ms,
        closing_utr_id=closing_edge.utr_id,
    )


def _finalize_path_flags(edges_chrono: list[ScoredEdge], base_flags: frozenset[str]) -> list[str]:
    flags = set(base_flags)
    if (
        edges_chrono
        and "SUPERNODE_HALT" not in flags
        and all(
            edge.score_breakdown.cold_edge >= _COLD_CHAIN_EDGE_THRESHOLD
            for edge in edges_chrono
        )
    ):
        flags.add("COLD_CHAIN")
    return sorted(flags)


def investigate(
    repo: GraphRepository,
    config: InvestigationConfig,
) -> InvestigationResult:
    """Execute Reverse Temporal Beam Search upstream from `config.suspect_hash`.

    Traces funds backward within temporal and clock-skew bounds, applies deterministic
    multi-factor hop scoring, detects split-and-recombine smurfing clusters, halts at
    supernodes and cash breaks, and protects against round-tripping and clock-skew loops.
    """
    t_start = time.perf_counter()

    nodes_expanded = 0
    edges_scanned = 0

    # Per-investigation caches avoid redundant repository roundtrips when multiple
    # beam states inspect the same accounts or relationships.
    profile_cache: dict[str, NodeProfile | None] = {}
    rel_cache: dict[tuple[str, str], RelationshipEdge | None] = {}
    incoming_cache: dict[tuple[str, int, int], list[TransactionEdge]] = {}

    def _get_profile(account_hash: str) -> NodeProfile | None:
        if account_hash not in profile_cache:
            profile_cache[account_hash] = repo.get_node_profile(account_hash)
        return profile_cache[account_hash]

    def _is_supernode(account_hash: str) -> bool:
        profile = _get_profile(account_hash)
        return bool(profile is not None and profile.is_supernode)

    def _get_relationship(from_hash: str, to_hash: str) -> RelationshipEdge | None:
        key = (from_hash, to_hash)
        if key not in rel_cache:
            rel_cache[key] = repo.get_relationship(from_hash, to_hash)
        return rel_cache[key]

    def _get_incoming(
        to_hash: str,
        start_ms: int,
        end_ms: int,
    ) -> list[TransactionEdge]:
        key = (to_hash, start_ms, end_ms)
        if key not in incoming_cache:
            incoming_cache[key] = repo.get_incoming_edges(to_hash, start_ms, end_ms)
        return incoming_cache[key]

    stopped_supernodes_set: set[str] = set()
    cycles_by_key: dict[frozenset[str], CycleDetection] = {}
    completed_states: list[_BeamState] = []

    # Guard: if the suspect node itself is flagged as a supernode, halt immediately.
    if _is_supernode(config.suspect_hash):
        stopped_supernodes_set.add(config.suspect_hash)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        return InvestigationResult(
            suspect_hash=config.suspect_hash,
            anchor_time_ms=config.anchor_time_ms,
            anchor_amount_paise=config.anchor_amount_paise,
            paths=[],
            cycles_detected=[],
            stopped_supernodes=sorted(stopped_supernodes_set),
            metrics=InvestigationMetrics(
                elapsed_ms=elapsed_ms,
                nodes_expanded=0,
                edges_scanned=0,
            ),
        )

    root_state = _BeamState(
        current_node=config.suspect_hash,
        last_tx_time_ms=config.anchor_time_ms,
        target_amount_paise=config.anchor_amount_paise,
        depth=0,
        edges_rev=(),
        visited_utrs=frozenset(),
        path_nodes=frozenset({config.suspect_hash}),
        flags=frozenset(),
        log_hop_sum=0.0,
        confidence=1.0,
    )

    beam: list[_BeamState] = [root_state]
    heap_tie_counter = 0

    for _level in range(config.max_depth):
        if not beam:
            break

        # Max-heap via negated confidence: (-confidence, tie_counter, state)
        next_level_heap: list[tuple[float, int, _BeamState]] = []

        for state in beam:
            # Edge Case 1: Supernode Cutoff — check BEFORE querying incoming edges.
            if state.depth > 0 and _is_supernode(state.current_node):
                stopped_supernodes_set.add(state.current_node)
                completed_states.append(
                    _BeamState(
                        current_node=state.current_node,
                        last_tx_time_ms=state.last_tx_time_ms,
                        target_amount_paise=state.target_amount_paise,
                        depth=state.depth,
                        edges_rev=state.edges_rev,
                        visited_utrs=state.visited_utrs,
                        path_nodes=state.path_nodes,
                        flags=state.flags | {"SUPERNODE_HALT"},
                        log_hop_sum=state.log_hop_sum,
                        confidence=state.confidence * _SUPERNODE_HALT_FACTOR,
                    )
                )
                continue

            start_ms = state.last_tx_time_ms - config.lookback_window_ms
            end_ms = state.last_tx_time_ms + config.clock_skew_buffer_ms

            nodes_expanded += 1
            incoming_edges = _get_incoming(state.current_node, start_ms, end_ms)
            edges_scanned += len(incoming_edges)

            # Filter visited UTRs and dust transfers
            dust_threshold = (
                0.0
                if config.include_dust
                else state.target_amount_paise * config.min_amount_ratio
            )
            candidates: list[TransactionEdge] = []
            for edge in incoming_edges:
                if edge.utr_id in state.visited_utrs:
                    continue
                if not config.include_dust and edge.amount_paise < dust_threshold:
                    continue
                candidates.append(edge)

            if not candidates:
                if state.edges_rev:
                    completed_states.append(state)
                continue

            # Precompute cold-edge familiarity scores in O(1) per candidate
            cold_scores: dict[str, float] = {}
            for edge in candidates:
                rel = _get_relationship(edge.from_hash, edge.to_hash)
                cold_scores[edge.utr_id] = compute_cold_edge_score(rel, edge.timestamp_ms)

            # Edge Case 3: Split & Recombine (Fan-In / Smurfing) detection
            split_boost_map = detect_split_recombine(
                candidates=candidates,
                cold_scores=cold_scores,
                last_tx_time_ms=state.last_tx_time_ms,
                target_amount_paise=state.target_amount_paise,
                split_window_ms=config.split_recombine_window_ms,
                clock_skew_buffer_ms=config.clock_skew_buffer_ms,
            )

            expanded_any = False
            emitted_cycle_branch = False

            for edge in candidates:
                is_split_leg = edge.utr_id in split_boost_map
                boosted_amount = split_boost_map.get(edge.utr_id)

                hop_score, breakdown = score_hop(
                    edge=edge,
                    last_tx_time_ms=state.last_tx_time_ms,
                    target_amount_paise=state.target_amount_paise,
                    cold_edge_score=cold_scores[edge.utr_id],
                    boosted_amount_score=boosted_amount,
                )

                new_depth = state.depth + 1
                new_log_sum = state.log_hop_sum + math.log(max(hop_score, _EPSILON))
                new_confidence = compute_path_confidence(new_log_sum, new_depth)

                scored_edge = ScoredEdge(
                    utr_id=edge.utr_id,
                    from_hash=edge.from_hash,
                    to_hash=edge.to_hash,
                    amount_paise=edge.amount_paise,
                    timestamp_ms=edge.timestamp_ms,
                    channel=edge.channel,
                    origin_bank_id=edge.origin_bank_id,
                    provenance_locked=True,
                    hop_score=hop_score,
                    score_breakdown=breakdown,
                )

                edge_flags = set(state.flags)
                if is_split_leg:
                    edge_flags.add("SPLIT_RECOMBINE")
                if edge.channel in CASH_BREAK_CHANNELS:
                    edge_flags.add("CASH_BREAK")

                new_edges_rev = state.edges_rev + (scored_edge,)
                new_visited_utrs = state.visited_utrs | {edge.utr_id}

                # Edge Case 2: Cycle & Clock-Skew Loop Protection
                if edge.from_hash in state.path_nodes:
                    cycle = _extract_cycle(state, edge)
                    if cycle.duration_ms <= config.cycle_alert_window_ms:
                        cycle_key = frozenset(cycle.utr_ids)
                        if cycle_key not in cycles_by_key:
                            cycles_by_key[cycle_key] = cycle
                        edge_flags.add("CYCLE_DETECTED")
                        completed_states.append(
                            _BeamState(
                                current_node=edge.from_hash,
                                last_tx_time_ms=edge.timestamp_ms,
                                target_amount_paise=edge.amount_paise,
                                depth=new_depth,
                                edges_rev=new_edges_rev,
                                visited_utrs=new_visited_utrs,
                                path_nodes=state.path_nodes,
                                flags=frozenset(edge_flags),
                                log_hop_sum=new_log_sum,
                                confidence=new_confidence,
                            )
                        )
                        emitted_cycle_branch = True
                    # Never expand a node already on this path
                    continue

                # Edge Case 4: Cash Break Endpoints — terminate digital trail here
                if edge.channel in CASH_BREAK_CHANNELS:
                    completed_states.append(
                        _BeamState(
                            current_node=edge.from_hash,
                            last_tx_time_ms=edge.timestamp_ms,
                            target_amount_paise=edge.amount_paise,
                            depth=new_depth,
                            edges_rev=new_edges_rev,
                            visited_utrs=new_visited_utrs,
                            path_nodes=state.path_nodes | {edge.from_hash},
                            flags=frozenset(edge_flags),
                            log_hop_sum=new_log_sum,
                            confidence=new_confidence,
                        )
                    )
                    expanded_any = True
                    continue

                # Push valid next state into max-heap priority queue
                next_state = _BeamState(
                    current_node=edge.from_hash,
                    last_tx_time_ms=edge.timestamp_ms,
                    target_amount_paise=edge.amount_paise,
                    depth=new_depth,
                    edges_rev=new_edges_rev,
                    visited_utrs=new_visited_utrs,
                    path_nodes=state.path_nodes | {edge.from_hash},
                    flags=frozenset(edge_flags),
                    log_hop_sum=new_log_sum,
                    confidence=new_confidence,
                )
                heap_tie_counter += 1
                heapq.heappush(
                    next_level_heap,
                    (-new_confidence, heap_tie_counter, next_state),
                )
                expanded_any = True

            # If no candidate expanded or emitted a cycle (e.g., all candidates were stale cycles),
            # emit the current partial path as completed.
            if not expanded_any and not emitted_cycle_branch and state.edges_rev:
                completed_states.append(state)

        # Beam pruning: keep only top `beam_width` highest-scoring states for next hop level
        next_beam: list[_BeamState] = []
        while next_level_heap and len(next_beam) < config.beam_width:
            _, _, best_state = heapq.heappop(next_level_heap)
            next_beam.append(best_state)
        beam = next_beam

    # Emit states that reached max_depth (checking supernode status on terminal nodes)
    for state in beam:
        if not state.edges_rev:
            continue
        flags = state.flags
        confidence = state.confidence
        if _is_supernode(state.current_node):
            stopped_supernodes_set.add(state.current_node)
            flags = flags | {"SUPERNODE_HALT"}
            confidence *= _SUPERNODE_HALT_FACTOR
        completed_states.append(
            _BeamState(
                current_node=state.current_node,
                last_tx_time_ms=state.last_tx_time_ms,
                target_amount_paise=state.target_amount_paise,
                depth=state.depth,
                edges_rev=state.edges_rev,
                visited_utrs=state.visited_utrs,
                path_nodes=state.path_nodes,
                flags=flags,
                log_hop_sum=state.log_hop_sum,
                confidence=confidence,
            )
        )

    # Deduplicate completed paths by ordered UTR sequence, keeping highest confidence
    deduped: dict[tuple[str, ...], tuple[float, list[str], list[ScoredEdge]]] = {}
    for state in completed_states:
        edges_chrono = list(reversed(state.edges_rev))
        utr_key = tuple(edge.utr_id for edge in edges_chrono)
        flags_list = _finalize_path_flags(edges_chrono, state.flags)
        existing = deduped.get(utr_key)
        if existing is None or state.confidence > existing[0]:
            deduped[utr_key] = (state.confidence, flags_list, edges_chrono)

    ranked_items = sorted(
        deduped.items(),
        key=lambda item: (-item[1][0], item[0]),
    )[: config.max_results]

    scored_paths = [
        ScoredPath(
            path_id=f"P{idx}",
            confidence=conf,
            flags=flags_list,
            edges=edges_chrono,
        )
        for idx, (_key, (conf, flags_list, edges_chrono)) in enumerate(
            ranked_items, start=1
        )
    ]

    cycles_list = sorted(
        cycles_by_key.values(),
        key=lambda c: (c.duration_ms, c.utr_ids),
    )

    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    return InvestigationResult(
        suspect_hash=config.suspect_hash,
        anchor_time_ms=config.anchor_time_ms,
        anchor_amount_paise=config.anchor_amount_paise,
        paths=scored_paths,
        cycles_detected=cycles_list,
        stopped_supernodes=sorted(stopped_supernodes_set),
        metrics=InvestigationMetrics(
            elapsed_ms=elapsed_ms,
            nodes_expanded=nodes_expanded,
            edges_scanned=edges_scanned,
        ),
    )
