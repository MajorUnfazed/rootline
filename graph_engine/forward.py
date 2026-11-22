"""Forward Contagion Tracing (`trace_forward`) and Bidirectional Bridge Search (`trace_between`)."""

from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass
from typing import Iterable

from graph_engine.flow import allocate_conserved_flow
from graph_engine.models import (
    CASH_BREAK_CHANNELS,
    BridgeTraceResult,
    CashOutEndpoint,
    CycleDetection,
    ForwardTraceConfig,
    ForwardTraceResult,
    InvestigationMetrics,
    NodeProfile,
    RelationshipEdge,
    ScoreBreakdown,
    ScoredEdge,
    ScoredPath,
    TransactionEdge,
)
from graph_engine.repository import GraphRepository
from graph_engine.scoring import (
    compute_amount_score,
    compute_hop_score,
    compute_path_confidence,
    compute_time_score,
    evaluate_cold_edge,
)

_EPSILON: float = 1e-6
_COLD_CHAIN_EDGE_THRESHOLD: float = 0.85
_SUPERNODE_HALT_FACTOR: float = 0.65


@dataclass(slots=True)
class _ForwardBeamState:
    """Internal search state for chronological forward traversal."""

    current_node: str
    last_tx_time_ms: int
    target_amount_paise: int
    depth: int
    edges: tuple[ScoredEdge, ...]
    visited_utrs: frozenset[str]
    path_nodes: frozenset[str]
    flags: frozenset[str]
    log_hop_sum: float
    confidence: float


@dataclass(slots=True)
class _BridgeHalfState:
    """Internal frontier state for one side of bidirectional bridge search."""

    current_node: str
    last_tx_time_ms: int
    target_amount_paise: int
    depth: int
    edges: tuple[ScoredEdge, ...]  # forward: chronological; backward: reverse (target-side first)
    visited_utrs: frozenset[str]
    path_nodes: frozenset[str]
    flags: frozenset[str]
    log_hop_sum: float
    confidence: float


def _extract_forward_cycle(
    state: _ForwardBeamState,
    closing_edge: TransactionEdge,
) -> CycleDetection:
    """Extract chronological cycle when `closing_edge.to_hash` re-enters `state.path_nodes`."""
    target_node = closing_edge.to_hash

    if target_node == state.current_node:
        return CycleDetection(
            cycle_nodes=(target_node, target_node),
            utr_ids=(closing_edge.utr_id,),
            duration_ms=0,
            closing_utr_id=closing_edge.utr_id,
        )

    start_idx = -1
    for idx, hop in enumerate(state.edges):
        if hop.from_hash == target_node:
            start_idx = idx
            break

    cycle_utrs: list[str] = []
    cycle_nodes: list[str] = []
    timestamps: list[int] = []

    if start_idx >= 0:
        for hop in state.edges[start_idx:]:
            if not cycle_nodes:
                cycle_nodes.append(hop.from_hash)
            cycle_nodes.append(hop.to_hash)
            cycle_utrs.append(hop.utr_id)
            timestamps.append(hop.timestamp_ms)

    if not cycle_nodes:
        cycle_nodes.append(closing_edge.from_hash)
    cycle_nodes.append(closing_edge.to_hash)
    cycle_utrs.append(closing_edge.utr_id)
    timestamps.append(closing_edge.timestamp_ms)

    duration_ms = max(timestamps) - min(timestamps) if timestamps else 0
    return CycleDetection(
        cycle_nodes=tuple(cycle_nodes),
        utr_ids=tuple(cycle_utrs),
        duration_ms=duration_ms,
        closing_utr_id=closing_edge.utr_id,
    )


def _finalize_flags(edges_chrono: list[ScoredEdge], base_flags: frozenset[str]) -> list[str]:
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


def _make_repo_caches(repo: GraphRepository, enable_supernode_cutoff: bool):
    """Build per-call lookup caches with opportunistic batch prefetching."""
    batch_profiles_fn = getattr(repo, "get_node_profiles_batch", None)
    if not callable(batch_profiles_fn):
        batch_profiles_fn = None
    batch_rels_fn = getattr(repo, "get_relationships_batch", None)
    if not callable(batch_rels_fn):
        batch_rels_fn = None

    profile_cache: dict[str, NodeProfile | None] = {}
    rel_cache: dict[tuple[str, str], RelationshipEdge | None] = {}
    outgoing_cache: dict[tuple[str, int, int], list[TransactionEdge]] = {}
    incoming_cache: dict[tuple[str, int, int], list[TransactionEdge]] = {}

    def prefetch_profiles(account_hashes: Iterable[str]) -> None:
        if not enable_supernode_cutoff:
            return
        missing = list(dict.fromkeys(h for h in account_hashes if h not in profile_cache))
        if not missing:
            return
        if batch_profiles_fn is not None and len(missing) > 1:
            found: dict[str, NodeProfile] = batch_profiles_fn(missing)
            for h in missing:
                profile_cache[h] = found.get(h)
        else:
            for h in missing:
                profile_cache[h] = repo.get_node_profile(h)

    def is_supernode(account_hash: str) -> bool:
        if not enable_supernode_cutoff:
            return False
        if account_hash not in profile_cache:
            profile_cache[account_hash] = repo.get_node_profile(account_hash)
        prof = profile_cache[account_hash]
        return bool(prof is not None and prof.is_supernode)

    def prefetch_relationships(pairs: Iterable[tuple[str, str]]) -> None:
        missing = list(dict.fromkeys(p for p in pairs if p not in rel_cache))
        if not missing:
            return
        if batch_rels_fn is not None and len(missing) > 1:
            found: dict[tuple[str, str], RelationshipEdge] = batch_rels_fn(missing)
            for p in missing:
                rel_cache[p] = found.get(p)
        else:
            for from_h, to_h in missing:
                rel_cache[(from_h, to_h)] = repo.get_relationship(from_h, to_h)

    def get_relationship(from_hash: str, to_hash: str) -> RelationshipEdge | None:
        key = (from_hash, to_hash)
        if key not in rel_cache:
            rel_cache[key] = repo.get_relationship(from_hash, to_hash)
        return rel_cache[key]

    def get_outgoing(from_hash: str, start_ms: int, end_ms: int) -> list[TransactionEdge]:
        key = (from_hash, start_ms, end_ms)
        if key not in outgoing_cache:
            outgoing_cache[key] = repo.get_outgoing_edges(from_hash, start_ms, end_ms)
        return outgoing_cache[key]

    def get_incoming(to_hash: str, start_ms: int, end_ms: int) -> list[TransactionEdge]:
        key = (to_hash, start_ms, end_ms)
        if key not in incoming_cache:
            incoming_cache[key] = repo.get_incoming_edges(to_hash, start_ms, end_ms)
        return incoming_cache[key]

    return (
        prefetch_profiles,
        is_supernode,
        prefetch_relationships,
        get_relationship,
        get_outgoing,
        get_incoming,
    )


def trace_forward(
    repo: GraphRepository,
    config: ForwardTraceConfig,
) -> ForwardTraceResult:
    """Execute Forward Temporal Beam Search downstream from a compromised account.

    Follows outgoing edges via `idx_tx_from_time` within
    `[last_tx_time_ms - clock_skew_buffer_ms, last_tx_time_ms + forward_window_ms]`,
    enforcing supernode cutoffs, cycle/clock-skew loop guards, warm-up volume anomaly
    detection, and terminal physical cash-out (`ATM_OUT` / `COUNTER`) discovery.
    """
    t_start = time.perf_counter()

    (
        prefetch_profiles,
        is_supernode,
        prefetch_relationships,
        get_relationship,
        get_outgoing,
        _get_incoming,
    ) = _make_repo_caches(repo, config.enable_supernode_cutoff)

    nodes_expanded = 0
    edges_scanned = 0
    stopped_supernodes_set: set[str] = set()
    cycles_by_key: dict[frozenset[str], CycleDetection] = {}
    completed_states: list[_ForwardBeamState] = []

    if is_supernode(config.source_hash):
        stopped_supernodes_set.add(config.source_hash)
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        return ForwardTraceResult(
            source_hash=config.source_hash,
            anchor_time_ms=config.anchor_time_ms,
            anchor_amount_paise=config.anchor_amount_paise,
            paths=[],
            cash_out_endpoints=[],
            cycles_detected=[],
            stopped_supernodes=sorted(stopped_supernodes_set),
            flow_summary=allocate_conserved_flow([], config.anchor_amount_paise),
            metrics=InvestigationMetrics(elapsed_ms=elapsed_ms, nodes_expanded=0, edges_scanned=0),
        )

    root = _ForwardBeamState(
        current_node=config.source_hash,
        last_tx_time_ms=config.anchor_time_ms,
        target_amount_paise=config.anchor_amount_paise,
        depth=0,
        edges=(),
        visited_utrs=frozenset(),
        path_nodes=frozenset({config.source_hash}),
        flags=frozenset(),
        log_hop_sum=0.0,
        confidence=1.0,
    )

    beam: list[_ForwardBeamState] = [root]
    heap_tie_counter = 0

    for level in range(config.max_depth):
        if not beam:
            break

        if level > 0:
            prefetch_profiles(state.current_node for state in beam)

        next_level_heap: list[tuple[float, int, _ForwardBeamState]] = []

        for state in beam:
            # Supernode Cutoff — halt BEFORE fetching outgoing edges of a supernode.
            if state.depth > 0 and is_supernode(state.current_node):
                stopped_supernodes_set.add(state.current_node)
                completed_states.append(
                    _ForwardBeamState(
                        current_node=state.current_node,
                        last_tx_time_ms=state.last_tx_time_ms,
                        target_amount_paise=state.target_amount_paise,
                        depth=state.depth,
                        edges=state.edges,
                        visited_utrs=state.visited_utrs,
                        path_nodes=state.path_nodes,
                        flags=state.flags | {"SUPERNODE_HALT"},
                        log_hop_sum=state.log_hop_sum,
                        confidence=state.confidence * _SUPERNODE_HALT_FACTOR,
                    )
                )
                continue

            start_ms = state.last_tx_time_ms - config.clock_skew_buffer_ms
            end_ms = state.last_tx_time_ms + config.forward_window_ms

            nodes_expanded += 1
            outgoing_edges = get_outgoing(state.current_node, start_ms, end_ms)
            edges_scanned += len(outgoing_edges)

            dust_threshold = (
                0.0
                if config.include_dust
                else state.target_amount_paise * config.min_amount_ratio
            )
            candidates: list[TransactionEdge] = []
            for edge in outgoing_edges:
                if edge.utr_id in state.visited_utrs:
                    continue
                if not config.include_dust and edge.amount_paise < dust_threshold:
                    continue
                candidates.append(edge)

            if not candidates:
                if state.edges:
                    completed_states.append(state)
                continue

            prefetch_relationships((edge.from_hash, edge.to_hash) for edge in candidates)
            prefetch_profiles(edge.to_hash for edge in candidates)

            expanded_any = False
            emitted_cycle_branch = False

            for edge in candidates:
                rel = get_relationship(edge.from_hash, edge.to_hash)
                cold_s, is_vol_anomaly = evaluate_cold_edge(
                    rel,
                    edge.timestamp_ms,
                    edge.amount_paise,
                )
                # Forward pass-through delay: delta_t = max(0, edge.timestamp_ms - last_tx_time_ms)
                time_s = compute_time_score(edge.timestamp_ms, state.last_tx_time_ms)
                amount_s = compute_amount_score(edge.amount_paise, state.target_amount_paise)
                hop_score = compute_hop_score(time_s, amount_s, cold_s)
                breakdown = ScoreBreakdown(time=time_s, amount=amount_s, cold_edge=cold_s)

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
                if is_vol_anomaly:
                    edge_flags.add("VOLUME_ANOMALY")

                new_edges = state.edges + (scored_edge,)
                new_visited_utrs = state.visited_utrs | {edge.utr_id}

                # Cycle & clock-skew loop guard
                if edge.to_hash in state.path_nodes:
                    cycle = _extract_forward_cycle(state, edge)
                    if cycle.duration_ms <= config.cycle_alert_window_ms:
                        cycle_key = frozenset(cycle.utr_ids)
                        if cycle_key not in cycles_by_key:
                            cycles_by_key[cycle_key] = cycle
                        edge_flags.add("CYCLE_DETECTED")
                        completed_states.append(
                            _ForwardBeamState(
                                current_node=edge.to_hash,
                                last_tx_time_ms=edge.timestamp_ms,
                                target_amount_paise=edge.amount_paise,
                                depth=new_depth,
                                edges=new_edges,
                                visited_utrs=new_visited_utrs,
                                path_nodes=state.path_nodes,
                                flags=frozenset(edge_flags),
                                log_hop_sum=new_log_sum,
                                confidence=new_confidence,
                            )
                        )
                        emitted_cycle_branch = True
                    continue

                # Cash-out terminal detection (ATM_OUT / COUNTER)
                if edge.channel in CASH_BREAK_CHANNELS:
                    edge_flags.add("CASH_OUT_ENDPOINT")
                    completed_states.append(
                        _ForwardBeamState(
                            current_node=edge.to_hash,
                            last_tx_time_ms=edge.timestamp_ms,
                            target_amount_paise=edge.amount_paise,
                            depth=new_depth,
                            edges=new_edges,
                            visited_utrs=new_visited_utrs,
                            path_nodes=state.path_nodes | {edge.to_hash},
                            flags=frozenset(edge_flags),
                            log_hop_sum=new_log_sum,
                            confidence=new_confidence,
                        )
                    )
                    expanded_any = True
                    continue

                next_state = _ForwardBeamState(
                    current_node=edge.to_hash,
                    last_tx_time_ms=edge.timestamp_ms,
                    target_amount_paise=edge.amount_paise,
                    depth=new_depth,
                    edges=new_edges,
                    visited_utrs=new_visited_utrs,
                    path_nodes=state.path_nodes | {edge.to_hash},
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

            if not expanded_any and not emitted_cycle_branch and state.edges:
                completed_states.append(state)

        next_beam: list[_ForwardBeamState] = []
        while next_level_heap and len(next_beam) < config.beam_width:
            _, _, best_state = heapq.heappop(next_level_heap)
            next_beam.append(best_state)
        beam = next_beam

    # Finalize frontier states reaching max_depth
    if beam:
        prefetch_profiles(state.current_node for state in beam)
    for state in beam:
        if not state.edges:
            continue
        flags = state.flags
        confidence = state.confidence
        if is_supernode(state.current_node):
            stopped_supernodes_set.add(state.current_node)
            flags = flags | {"SUPERNODE_HALT"}
            confidence *= _SUPERNODE_HALT_FACTOR
        completed_states.append(
            _ForwardBeamState(
                current_node=state.current_node,
                last_tx_time_ms=state.last_tx_time_ms,
                target_amount_paise=state.target_amount_paise,
                depth=state.depth,
                edges=state.edges,
                visited_utrs=state.visited_utrs,
                path_nodes=state.path_nodes,
                flags=flags,
                log_hop_sum=state.log_hop_sum,
                confidence=confidence,
            )
        )

    # Deduplicate and rank descending by confidence
    deduped: dict[tuple[str, ...], tuple[float, list[str], list[ScoredEdge]]] = {}
    for state in completed_states:
        edges_chrono = list(state.edges)
        utr_key = tuple(e.utr_id for e in edges_chrono)
        flags_list = _finalize_flags(edges_chrono, state.flags)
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

    # Collect unique cash-out endpoints across ranked paths
    cash_out_endpoints: list[CashOutEndpoint] = []
    seen_cash_utrs: set[str] = set()
    for path in scored_paths:
        if not path.edges:
            continue
        tail = path.edges[-1]
        if tail.channel in CASH_BREAK_CHANNELS and tail.utr_id not in seen_cash_utrs:
            seen_cash_utrs.add(tail.utr_id)
            cash_out_endpoints.append(
                CashOutEndpoint(
                    utr_id=tail.utr_id,
                    from_hash=tail.from_hash,
                    to_hash=tail.to_hash,
                    channel=tail.channel,
                    amount_paise=tail.amount_paise,
                    timestamp_ms=tail.timestamp_ms,
                    origin_bank_id=tail.origin_bank_id,
                    path_id=path.path_id,
                )
            )

    flow_summary = allocate_conserved_flow(scored_paths, config.anchor_amount_paise)
    cycles_list = sorted(cycles_by_key.values(), key=lambda c: (c.duration_ms, c.utr_ids))

    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    return ForwardTraceResult(
        source_hash=config.source_hash,
        anchor_time_ms=config.anchor_time_ms,
        anchor_amount_paise=config.anchor_amount_paise,
        paths=scored_paths,
        cash_out_endpoints=cash_out_endpoints,
        cycles_detected=cycles_list,
        stopped_supernodes=sorted(stopped_supernodes_set),
        flow_summary=flow_summary,
        metrics=InvestigationMetrics(
            elapsed_ms=elapsed_ms,
            nodes_expanded=nodes_expanded,
            edges_scanned=edges_scanned,
        ),
    )


def trace_between(
    repo: GraphRepository,
    source_hash: str,
    target_hash: str,
    start_time_ms: int,
    end_time_ms: int,
    amount_paise: int,
    max_depth: int = 6,
    beam_width: int = 25,
    *,
    clock_skew_buffer_ms: int = 10_000,
    min_amount_ratio: float = 0.02,
    include_dust: bool = False,
    max_results: int = 25,
    enable_supernode_cutoff: bool = True,
) -> BridgeTraceResult:
    """Bidirectional Temporal Meet-in-the-Middle Search between `source_hash` and `target_hash`.

    Expands forward up to `ceil(max_depth / 2)` hops from `source_hash` and backward up to
    `floor(max_depth / 2)` hops from `target_hash` within `[start_time_ms, end_time_ms]`,
    intersecting frontiers at causally ordered, collision-free intermediate nodes.
    """
    if not source_hash or not target_hash:
        raise ValueError("source_hash and target_hash must be non-empty")
    if start_time_ms > end_time_ms:
        raise ValueError("start_time_ms must be <= end_time_ms")
    if amount_paise <= 0:
        raise ValueError("amount_paise must be positive")
    if max_depth < 1:
        raise ValueError("max_depth must be at least 1")
    if beam_width < 1:
        raise ValueError("beam_width must be at least 1")

    t_start = time.perf_counter()

    (
        prefetch_profiles,
        is_supernode,
        prefetch_relationships,
        get_relationship,
        get_outgoing,
        get_incoming,
    ) = _make_repo_caches(repo, enable_supernode_cutoff)

    nodes_expanded = 0
    edges_scanned = 0
    stopped_supernodes_set: set[str] = set()

    fwd_max_depth = (max_depth + 1) // 2
    bwd_max_depth = max_depth // 2

    fwd_root = _BridgeHalfState(
        current_node=source_hash,
        last_tx_time_ms=start_time_ms,
        target_amount_paise=amount_paise,
        depth=0,
        edges=(),
        visited_utrs=frozenset(),
        path_nodes=frozenset({source_hash}),
        flags=frozenset(),
        log_hop_sum=0.0,
        confidence=1.0,
    )
    bwd_root = _BridgeHalfState(
        current_node=target_hash,
        last_tx_time_ms=end_time_ms,
        target_amount_paise=amount_paise,
        depth=0,
        edges=(),
        visited_utrs=frozenset(),
        path_nodes=frozenset({target_hash}),
        flags=frozenset(),
        log_hop_sum=0.0,
        confidence=1.0,
    )

    fwd_by_node: dict[str, list[_BridgeHalfState]] = {source_hash: [fwd_root]}
    bwd_by_node: dict[str, list[_BridgeHalfState]] = {target_hash: [bwd_root]}

    # ------------------------------------------------------------------
    # 1. Forward half-search: source_hash -> ... (up to ceil(max_depth / 2))
    # ------------------------------------------------------------------
    fwd_beam: list[_BridgeHalfState] = [fwd_root]
    tie_counter = 0

    for level in range(fwd_max_depth):
        if not fwd_beam:
            break
        if level > 0:
            prefetch_profiles(s.current_node for s in fwd_beam)

        next_heap: list[tuple[float, int, _BridgeHalfState]] = []
        for state in fwd_beam:
            # Do not expand past target_hash or supernodes
            if state.depth > 0 and state.current_node == target_hash:
                continue
            if state.depth > 0 and is_supernode(state.current_node):
                stopped_supernodes_set.add(state.current_node)
                continue

            q_start = (
                start_time_ms - clock_skew_buffer_ms
                if state.depth == 0
                else max(
                    start_time_ms - clock_skew_buffer_ms,
                    state.last_tx_time_ms - clock_skew_buffer_ms,
                )
            )
            q_end = end_time_ms + clock_skew_buffer_ms

            nodes_expanded += 1
            outgoing = get_outgoing(state.current_node, q_start, q_end)
            edges_scanned += len(outgoing)

            dust_min = 0.0 if include_dust else state.target_amount_paise * min_amount_ratio
            candidates = [
                e
                for e in outgoing
                if e.utr_id not in state.visited_utrs
                and e.to_hash not in state.path_nodes
                and (include_dust or e.amount_paise >= dust_min)
            ]
            if not candidates:
                continue

            prefetch_relationships((e.from_hash, e.to_hash) for e in candidates)
            prefetch_profiles(e.to_hash for e in candidates)

            for edge in candidates:
                rel = get_relationship(edge.from_hash, edge.to_hash)
                cold_s, is_anomaly = evaluate_cold_edge(rel, edge.timestamp_ms, edge.amount_paise)
                time_s = (
                    1.0
                    if state.depth == 0
                    else compute_time_score(edge.timestamp_ms, state.last_tx_time_ms)
                )
                amount_s = compute_amount_score(edge.amount_paise, state.target_amount_paise)
                hop_s = compute_hop_score(time_s, amount_s, cold_s)
                breakdown = ScoreBreakdown(time=time_s, amount=amount_s, cold_edge=cold_s)

                new_depth = state.depth + 1
                new_log = state.log_hop_sum + math.log(max(hop_s, _EPSILON))
                new_conf = compute_path_confidence(new_log, new_depth)

                flags = set(state.flags)
                if is_anomaly:
                    flags.add("VOLUME_ANOMALY")
                if edge.channel in CASH_BREAK_CHANNELS:
                    flags.add("CASH_BREAK")

                scored = ScoredEdge(
                    utr_id=edge.utr_id,
                    from_hash=edge.from_hash,
                    to_hash=edge.to_hash,
                    amount_paise=edge.amount_paise,
                    timestamp_ms=edge.timestamp_ms,
                    channel=edge.channel,
                    origin_bank_id=edge.origin_bank_id,
                    provenance_locked=True,
                    hop_score=hop_s,
                    score_breakdown=breakdown,
                )
                nxt = _BridgeHalfState(
                    current_node=edge.to_hash,
                    last_tx_time_ms=edge.timestamp_ms,
                    target_amount_paise=edge.amount_paise,
                    depth=new_depth,
                    edges=state.edges + (scored,),
                    visited_utrs=state.visited_utrs | {edge.utr_id},
                    path_nodes=state.path_nodes | {edge.to_hash},
                    flags=frozenset(flags),
                    log_hop_sum=new_log,
                    confidence=new_conf,
                )
                tie_counter += 1
                heapq.heappush(next_heap, (-new_conf, tie_counter, nxt))

        next_beam: list[_BridgeHalfState] = []
        while next_heap and len(next_beam) < beam_width:
            _, _, best = heapq.heappop(next_heap)
            next_beam.append(best)
            fwd_by_node.setdefault(best.current_node, []).append(best)
        fwd_beam = next_beam

    # ------------------------------------------------------------------
    # 2. Backward half-search: ... -> target_hash (up to floor(max_depth / 2))
    # ------------------------------------------------------------------
    bwd_beam: list[_BridgeHalfState] = [bwd_root]

    for level in range(bwd_max_depth):
        if not bwd_beam:
            break
        if level > 0:
            prefetch_profiles(s.current_node for s in bwd_beam)

        next_heap = []
        for state in bwd_beam:
            if state.depth > 0 and state.current_node == source_hash:
                continue
            if state.depth > 0 and is_supernode(state.current_node):
                stopped_supernodes_set.add(state.current_node)
                continue

            q_start = start_time_ms - clock_skew_buffer_ms
            q_end = (
                end_time_ms + clock_skew_buffer_ms
                if state.depth == 0
                else min(
                    end_time_ms + clock_skew_buffer_ms,
                    state.last_tx_time_ms + clock_skew_buffer_ms,
                )
            )

            nodes_expanded += 1
            incoming = get_incoming(state.current_node, q_start, q_end)
            edges_scanned += len(incoming)

            dust_min = 0.0 if include_dust else state.target_amount_paise * min_amount_ratio
            candidates = [
                e
                for e in incoming
                if e.utr_id not in state.visited_utrs
                and e.from_hash not in state.path_nodes
                and (include_dust or e.amount_paise >= dust_min)
            ]
            if not candidates:
                continue

            prefetch_relationships((e.from_hash, e.to_hash) for e in candidates)
            prefetch_profiles(e.from_hash for e in candidates)

            for edge in candidates:
                rel = get_relationship(edge.from_hash, edge.to_hash)
                cold_s, is_anomaly = evaluate_cold_edge(rel, edge.timestamp_ms, edge.amount_paise)
                time_s = (
                    1.0
                    if state.depth == 0
                    else compute_time_score(state.last_tx_time_ms, edge.timestamp_ms)
                )
                amount_s = compute_amount_score(edge.amount_paise, state.target_amount_paise)
                hop_s = compute_hop_score(time_s, amount_s, cold_s)
                breakdown = ScoreBreakdown(time=time_s, amount=amount_s, cold_edge=cold_s)

                new_depth = state.depth + 1
                new_log = state.log_hop_sum + math.log(max(hop_s, _EPSILON))
                new_conf = compute_path_confidence(new_log, new_depth)

                flags = set(state.flags)
                if is_anomaly:
                    flags.add("VOLUME_ANOMALY")
                if edge.channel in CASH_BREAK_CHANNELS:
                    flags.add("CASH_BREAK")

                scored = ScoredEdge(
                    utr_id=edge.utr_id,
                    from_hash=edge.from_hash,
                    to_hash=edge.to_hash,
                    amount_paise=edge.amount_paise,
                    timestamp_ms=edge.timestamp_ms,
                    channel=edge.channel,
                    origin_bank_id=edge.origin_bank_id,
                    provenance_locked=True,
                    hop_score=hop_s,
                    score_breakdown=breakdown,
                )
                nxt = _BridgeHalfState(
                    current_node=edge.from_hash,
                    last_tx_time_ms=edge.timestamp_ms,
                    target_amount_paise=edge.amount_paise,
                    depth=new_depth,
                    edges=state.edges + (scored,),
                    visited_utrs=state.visited_utrs | {edge.utr_id},
                    path_nodes=state.path_nodes | {edge.from_hash},
                    flags=frozenset(flags),
                    log_hop_sum=new_log,
                    confidence=new_conf,
                )
                tie_counter += 1
                heapq.heappush(next_heap, (-new_conf, tie_counter, nxt))

        next_beam = []
        while next_heap and len(next_beam) < beam_width:
            _, _, best = heapq.heappop(next_heap)
            next_beam.append(best)
            bwd_by_node.setdefault(best.current_node, []).append(best)
        bwd_beam = next_beam

    # ------------------------------------------------------------------
    # 3. Meet-in-the-Middle Frontier Intersection & Causal Stitching
    # ------------------------------------------------------------------
    shared_nodes = sorted(set(fwd_by_node.keys()) & set(bwd_by_node.keys()))
    stitched_dedup: dict[tuple[str, ...], tuple[float, int, list[str], list[ScoredEdge], str]] = {}

    for meet_node in shared_nodes:
        is_interior_meet = 1 if (meet_node != source_hash and meet_node != target_hash) else 0
        for f_state in fwd_by_node[meet_node]:
            for b_state in bwd_by_node[meet_node]:
                total_hops = len(f_state.edges) + len(b_state.edges)
                if total_hops < 1 or total_hops > max_depth:
                    continue
                if not f_state.visited_utrs.isdisjoint(b_state.visited_utrs):
                    continue
                if (f_state.path_nodes & b_state.path_nodes) != {meet_node}:
                    continue

                bwd_chrono = list(reversed(b_state.edges))

                # Causal timestamp check at the junction
                if f_state.edges and bwd_chrono:
                    fwd_last = f_state.edges[-1]
                    bwd_first = bwd_chrono[0]
                    if fwd_last.timestamp_ms > bwd_first.timestamp_ms + clock_skew_buffer_ms:
                        continue

                    # Re-score the junction hop with true inter-hop time & amount continuity
                    j_time = compute_time_score(bwd_first.timestamp_ms, fwd_last.timestamp_ms)
                    j_amt = compute_amount_score(bwd_first.amount_paise, fwd_last.amount_paise)
                    j_cold = bwd_first.score_breakdown.cold_edge
                    j_hop = compute_hop_score(j_time, j_amt, j_cold)
                    bwd_chrono[0] = ScoredEdge(
                        utr_id=bwd_first.utr_id,
                        from_hash=bwd_first.from_hash,
                        to_hash=bwd_first.to_hash,
                        amount_paise=bwd_first.amount_paise,
                        timestamp_ms=bwd_first.timestamp_ms,
                        channel=bwd_first.channel,
                        origin_bank_id=bwd_first.origin_bank_id,
                        provenance_locked=True,
                        hop_score=j_hop,
                        score_breakdown=ScoreBreakdown(time=j_time, amount=j_amt, cold_edge=j_cold),
                    )

                full_edges = list(f_state.edges) + bwd_chrono
                # Verify strict end-to-end causal timestamps across all consecutive hops
                causal_ok = True
                for prev_e, next_e in zip(full_edges, full_edges[1:]):
                    if prev_e.timestamp_ms > next_e.timestamp_ms + clock_skew_buffer_ms:
                        causal_ok = False
                        break
                if not causal_ok:
                    continue

                log_sum = sum(math.log(max(e.hop_score, _EPSILON)) for e in full_edges)
                confidence = compute_path_confidence(log_sum, len(full_edges))
                flags_list = _finalize_flags(full_edges, f_state.flags | b_state.flags)

                utr_key = tuple(e.utr_id for e in full_edges)
                existing = stitched_dedup.get(utr_key)
                # Prefer interior meeting nodes when the same UTR chain is found via multiple split points
                candidate_rank = (round(confidence, 6), is_interior_meet)
                if existing is None or candidate_rank > (round(existing[0], 6), existing[1]):
                    stitched_dedup[utr_key] = (
                        confidence,
                        is_interior_meet,
                        flags_list,
                        full_edges,
                        meet_node,
                    )

    ranked = sorted(
        stitched_dedup.items(),
        key=lambda item: (-item[1][0], item[0]),
    )[:max_results]

    bridge_paths: list[ScoredPath] = []
    meeting_nodes_set: set[str] = set()
    for idx, (_key, (conf, _interior, flags_list, edges_chrono, meet_node)) in enumerate(
        ranked, start=1
    ):
        bridge_paths.append(
            ScoredPath(
                path_id=f"B{idx}",
                confidence=conf,
                flags=flags_list,
                edges=edges_chrono,
            )
        )
        meeting_nodes_set.add(meet_node)

    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    return BridgeTraceResult(
        source_hash=source_hash,
        target_hash=target_hash,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
        amount_paise=amount_paise,
        bridge_paths=bridge_paths,
        meeting_nodes=sorted(meeting_nodes_set),
        stopped_supernodes=sorted(stopped_supernodes_set),
        metrics=InvestigationMetrics(
            elapsed_ms=elapsed_ms,
            nodes_expanded=nodes_expanded,
            edges_scanned=edges_scanned,
        ),
    )
