"""Reverse Temporal Beam Search engine with structural anomaly guards and diamond attribution."""

from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass
from typing import Iterable

from graph_engine.flow import allocate_conserved_flow
from graph_engine.models import (
    CASH_BREAK_CHANNELS,
    ConvergentOrigin,
    CycleDetection,
    FlowAttributionSummary,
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
    compute_path_confidence,
    detect_split_recombine,
    evaluate_cold_edge,
    score_hop,
)

_EPSILON: float = 1e-6
_COLD_CHAIN_EDGE_THRESHOLD: float = 0.85

# Principled origin-likelihood discount for trails forcibly halted at commercial
# supernodes (mega-merchants, payment gateways, bill aggregators): institutional hubs
# carry materially lower mule-origin probability than completed cold interbank chains.
_SUPERNODE_HALT_FACTOR: float = 0.65

# Prefix emission threshold: if the strongest upstream continuation into a non-root node
# breaks taint (not a cold amount-preserving transfer) and drops sharply below the path's
# mean hop score so far, also emit the prefix ending at `current_node` so true laundering
# origins aren't overwritten by unrelated historical inflows.
_PREFIX_DROP_RATIO: float = 0.65
_TAINT_COLD_THRESHOLD: float = 0.70
_TAINT_AMOUNT_THRESHOLD: float = 0.75

# Exact-amount commingled alternative threshold: when a non-root node has strong
# continuations AND a weak exact-amount alternative (e.g., recurring salary of identical
# size), emit it as a terminal non-expanded path for analyst contrast without walking past it.
_COMMINGLED_AMOUNT_THRESHOLD: float = 0.90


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
        return CycleDetection(
            cycle_nodes=(target_node, target_node),
            utr_ids=(closing_edge.utr_id,),
            duration_ms=0,
            closing_utr_id=closing_edge.utr_id,
        )

    match_idx = -1
    for idx in range(len(state.edges_rev) - 1, -1, -1):
        if state.edges_rev[idx].to_hash == target_node:
            match_idx = idx
            break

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


def _detect_convergent_origins(
    scored_paths: list[ScoredPath],
    stopped_supernodes: set[str],
    anchor_amount_paise: int,
) -> tuple[list[ScoredPath], list[ConvergentOrigin]]:
    """Aggregate scatter-gather diamond paths converging on the same upstream origin.

    Identifies terminal origins reached by >= 2 distinct paths through >= 2 distinct
    intermediate relay nodes and >= 2 distinct upstream UTRs, computes deduplicated
    attributed volume and combined confidence, and tags contributing paths with
    `"CONVERGENT_ORIGIN"`.
    """
    groups: dict[str, list[ScoredPath]] = {}
    for path in scored_paths:
        if len(path.edges) < 2:
            continue
        if "SUPERNODE_HALT" in path.flags:
            continue
        origin_hash = path.edges[0].from_hash
        if origin_hash in stopped_supernodes:
            continue
        groups.setdefault(origin_hash, []).append(path)

    convergent_origins: list[ConvergentOrigin] = []
    convergent_path_ids: set[str] = set()

    for origin_hash, group in groups.items():
        if len(group) < 2:
            continue

        distinct_upstream_utrs = {p.edges[0].utr_id for p in group}
        if len(distinct_upstream_utrs) < 2:
            continue

        # Internal relay nodes sit strictly between origin_hash and suspect_hash.
        intermediaries = sorted(
            {edge.to_hash for p in group for edge in p.edges[:-1]}
        )
        if len(intermediaries) < 2:
            continue

        # Ensure genuine branching across paths (distinct first-hop or last-hop relays)
        # rather than parallel UTRs traversing the exact same single linear relay chain.
        distinct_first_relays = {p.edges[0].to_hash for p in group}
        distinct_last_relays = {p.edges[-1].from_hash for p in group}
        if len(distinct_first_relays) < 2 and len(distinct_last_relays) < 2:
            continue

        # Allocate capacity-conserved flow across this origin's converging paths so shared
        # upstream/downstream bottleneck edges are never double-counted.
        group_flow = allocate_conserved_flow(group, anchor_amount_paise)
        total_attributed_paise = group_flow.total_attributed_paise

        attribution_ratio = (
            total_attributed_paise / anchor_amount_paise
            if anchor_amount_paise > 0
            else 0.0
        )

        mean_conf = sum(p.confidence for p in group) / len(group)
        max_conf = max(p.confidence for p in group)
        base_conf = 0.5 * max_conf + 0.5 * mean_conf
        multiplicity = min(1.0, (len(intermediaries) - 1) / 3.0)
        combined_confidence = min(
            1.0,
            base_conf + 0.08 * multiplicity * min(1.0, attribution_ratio),
        )

        path_ids = tuple(p.path_id for p in group)
        convergent_path_ids.update(path_ids)
        convergent_origins.append(
            ConvergentOrigin(
                origin_hash=origin_hash,
                origin_bank_id=group[0].edges[0].origin_bank_id,
                path_ids=path_ids,
                distinct_intermediaries=tuple(intermediaries),
                total_attributed_paise=total_attributed_paise,
                attribution_ratio=attribution_ratio,
                combined_confidence=combined_confidence,
            )
        )

    if not convergent_origins:
        return scored_paths, []

    convergent_origins.sort(
        key=lambda co: (-co.combined_confidence, -co.total_attributed_paise, co.origin_hash)
    )

    updated_paths = [
        ScoredPath(
            path_id=p.path_id,
            confidence=p.confidence,
            flags=sorted(set(p.flags) | {"CONVERGENT_ORIGIN"})
            if p.path_id in convergent_path_ids
            else p.flags,
            edges=p.edges,
        )
        for p in scored_paths
    ]
    return updated_paths, convergent_origins


def investigate(
    repo: GraphRepository,
    config: InvestigationConfig,
) -> InvestigationResult:
    """Execute Reverse Temporal Beam Search upstream from `config.suspect_hash`.

    Traces funds backward within temporal and clock-skew bounds, applies deterministic
    multi-factor hop scoring (with adversarial warm-up volume-spike defense), detects
    split-and-recombine smurfing clusters and scatter-gather diamond origins, halts at
    supernodes and cash breaks, and protects against round-tripping and clock-skew loops.
    """
    t_start = time.perf_counter()

    nodes_expanded = 0
    edges_scanned = 0

    # Opportunistic batch lookup detection preserves full GraphRepository Protocol compatibility.
    batch_profiles_fn = getattr(repo, "get_node_profiles_batch", None)
    if not callable(batch_profiles_fn):
        batch_profiles_fn = None
    batch_rels_fn = getattr(repo, "get_relationships_batch", None)
    if not callable(batch_rels_fn):
        batch_rels_fn = None

    profile_cache: dict[str, NodeProfile | None] = {}
    rel_cache: dict[tuple[str, str], RelationshipEdge | None] = {}
    incoming_cache: dict[tuple[str, int, int], list[TransactionEdge]] = {}

    def _prefetch_profiles(account_hashes: Iterable[str]) -> None:
        missing = list(dict.fromkeys(h for h in account_hashes if h not in profile_cache))
        if not missing:
            return
        if batch_profiles_fn is not None and len(missing) > 1:
            found: dict[str, NodeProfile] = batch_profiles_fn(missing)
            for account_hash in missing:
                profile_cache[account_hash] = found.get(account_hash)
        else:
            for account_hash in missing:
                profile_cache[account_hash] = repo.get_node_profile(account_hash)

    def _get_profile(account_hash: str) -> NodeProfile | None:
        if account_hash not in profile_cache:
            profile_cache[account_hash] = repo.get_node_profile(account_hash)
        return profile_cache[account_hash]

    def _is_supernode(account_hash: str) -> bool:
        if not config.enable_supernode_cutoff:
            return False
        profile = _get_profile(account_hash)
        return bool(profile is not None and profile.is_supernode)

    def _prefetch_relationships(pairs: Iterable[tuple[str, str]]) -> None:
        missing = list(dict.fromkeys(p for p in pairs if p not in rel_cache))
        if not missing:
            return
        if batch_rels_fn is not None and len(missing) > 1:
            found: dict[tuple[str, str], RelationshipEdge] = batch_rels_fn(missing)
            for pair in missing:
                rel_cache[pair] = found.get(pair)
        else:
            for from_h, to_h in missing:
                rel_cache[(from_h, to_h)] = repo.get_relationship(from_h, to_h)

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
            convergent_origins=[],
            flow_summary=allocate_conserved_flow([], config.anchor_amount_paise),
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

        # Batch prefetch node profiles for all active frontier states before checking supernodes.
        if config.enable_supernode_cutoff and _level > 0:
            _prefetch_profiles(state.current_node for state in beam)

        # Max-heap via negated confidence: (-confidence, tie_counter, parent_node, state)
        next_level_heap: list[tuple[float, int, str, _BeamState]] = []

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

            # Batch prefetch relationship pairs and candidate node profiles to avoid N+1 queries.
            _prefetch_relationships((edge.from_hash, edge.to_hash) for edge in candidates)
            if config.enable_supernode_cutoff:
                _prefetch_profiles(edge.from_hash for edge in candidates)

            # Compute cold-edge familiarity + adversarial warm-up volume-spike defense
            cold_scores: dict[str, float] = {}
            volume_anomalies: dict[str, bool] = {}
            for edge in candidates:
                rel = _get_relationship(edge.from_hash, edge.to_hash)
                cold_s, is_anomaly = evaluate_cold_edge(
                    rel,
                    edge.timestamp_ms,
                    edge.amount_paise,
                )
                cold_scores[edge.utr_id] = cold_s
                volume_anomalies[edge.utr_id] = is_anomaly

            # Edge Case 3: Split & Recombine (Fan-In / Smurfing) detection
            split_boost_map = detect_split_recombine(
                candidates=candidates,
                cold_scores=cold_scores,
                last_tx_time_ms=state.last_tx_time_ms,
                target_amount_paise=state.target_amount_paise,
                split_window_ms=config.split_recombine_window_ms,
                clock_skew_buffer_ms=config.clock_skew_buffer_ms,
            )

            # Pre-score all candidates so non-root weak-hop cutoff & prefix emission can decide
            # cleanly before queuing continuations.
            scored_candidates: list[
                tuple[
                    TransactionEdge,
                    bool,
                    float,
                    ScoredEdge,
                    set[str],
                    float,
                    float,
                ]
            ] = []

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
                if volume_anomalies[edge.utr_id]:
                    edge_flags.add("VOLUME_ANOMALY")
                if edge.channel in CASH_BREAK_CHANNELS:
                    edge_flags.add("CASH_BREAK")

                scored_candidates.append(
                    (
                        edge,
                        is_split_leg,
                        hop_score,
                        scored_edge,
                        edge_flags,
                        new_log_sum,
                        new_confidence,
                    )
                )

            # Determine strong continuations for non-root states (depth >= 1).
            # Root expansion (depth == 0) remains permissive so low-confidence direct
            # inflows (e.g., recurring friends or supernode refunds) are still surfaced.
            has_strong_continuation = False
            has_taint_continuation = False
            best_strong_hop_score = 0.0
            if state.depth >= 1:
                for (
                    edge,
                    is_split_leg,
                    hop_score,
                    scored_edge,
                    _edge_flags,
                    _new_log_sum,
                    _new_confidence,
                ) in scored_candidates:
                    if edge.from_hash in state.path_nodes:
                        continue
                    if is_split_leg or hop_score >= config.min_expand_hop_score:
                        has_strong_continuation = True
                        if hop_score > best_strong_hop_score:
                            best_strong_hop_score = hop_score
                        if is_split_leg or (
                            scored_edge.score_breakdown.cold_edge >= _TAINT_COLD_THRESHOLD
                            and scored_edge.score_breakdown.amount >= _TAINT_AMOUNT_THRESHOLD
                        ):
                            has_taint_continuation = True

                # If strong continuations exist, emit the prefix ending at `current_node`
                # only when no cold, amount-preserving continuation exists AND the best
                # incoming hop drops sharply below the chain's mean hop score (taint break).
                # Cold matching-amount sleeper hops preserve taint and should not be beaten
                # by their own shorter prefix.
                if has_strong_continuation and not has_taint_continuation:
                    current_mean_hop = math.exp(state.log_hop_sum / state.depth)
                    if best_strong_hop_score < _PREFIX_DROP_RATIO * current_mean_hop:
                        completed_states.append(state)

            expanded_any = False
            emitted_cycle_branch = False
            new_depth = state.depth + 1

            for (
                edge,
                is_split_leg,
                hop_score,
                scored_edge,
                edge_flags,
                new_log_sum,
                new_confidence,
            ) in scored_candidates:
                new_edges_rev = state.edges_rev + (scored_edge,)
                new_visited_utrs = state.visited_utrs | {edge.utr_id}

                # Edge Case 2: Cycle & Clock-Skew Loop Protection
                # Always evaluated before weak-hop cutoff so short-window cycles are preserved.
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

                # Principled Weak-Hop Cutoff on non-root states (depth >= 1):
                # Do not continue expanding through unrelated weak inflows (< min_expand_hop_score).
                is_weak_hop = (
                    state.depth >= 1
                    and not is_split_leg
                    and hop_score < config.min_expand_hop_score
                )
                if is_weak_hop:
                    # When a commingled middleman has BOTH a strong continuation AND an
                    # exact-amount weak alternative (e.g., recurring salary matching outflow),
                    # emit the weak alternative as a terminal (non-expanded) contrast path.
                    if (
                        has_strong_continuation
                        and scored_edge.score_breakdown.amount >= _COMMINGLED_AMOUNT_THRESHOLD
                    ):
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
                    (-new_confidence, heap_tie_counter, state.current_node, next_state),
                )
                expanded_any = True

            # If no strong continuation expanded (e.g., all incoming edges were weak noise
            # or stale cycles outside alert window), stop here and emit the current chain.
            if not expanded_any and not emitted_cycle_branch and state.edges_rev:
                completed_states.append(state)

        # Beam pruning with per-node & per-parent diversity cap so one chatty intermediate
        # account cannot monopolize the beam and starve other branches.
        next_beam: list[_BeamState] = []
        overflow: list[_BeamState] = []
        per_current_node_count: dict[str, int] = {}
        per_parent_node_count: dict[str, int] = {}

        while next_level_heap and len(next_beam) < config.beam_width:
            _, _, parent_node, candidate_state = heapq.heappop(next_level_heap)
            cur_node = candidate_state.current_node
            cur_cnt = per_current_node_count.get(cur_node, 0)
            par_cnt = per_parent_node_count.get(parent_node, 0)

            if (
                cur_cnt < config.max_states_per_node
                and par_cnt < config.max_states_per_node
            ):
                next_beam.append(candidate_state)
                per_current_node_count[cur_node] = cur_cnt + 1
                per_parent_node_count[parent_node] = par_cnt + 1
            elif len(overflow) < config.beam_width * 2:
                overflow.append(candidate_state)

        # Backfill remaining beam slots from parent-capped overflow only when distinct
        # branches < beam_width (still honoring per-current-node diversity cap first).
        if len(next_beam) < config.beam_width and overflow:
            for candidate_state in overflow:
                if len(next_beam) >= config.beam_width:
                    break
                cur_node = candidate_state.current_node
                cur_cnt = per_current_node_count.get(cur_node, 0)
                if cur_cnt < config.max_states_per_node:
                    next_beam.append(candidate_state)
                    per_current_node_count[cur_node] = cur_cnt + 1

        beam = next_beam

    # Emit states that reached max_depth (checking supernode status on terminal nodes)
    if config.enable_supernode_cutoff and beam:
        _prefetch_profiles(state.current_node for state in beam)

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

    # Scatter-gather diamond attribution across ranked completed paths
    scored_paths, convergent_origins = _detect_convergent_origins(
        scored_paths=scored_paths,
        stopped_supernodes=stopped_supernodes_set,
        anchor_amount_paise=config.anchor_amount_paise,
    )

    # Capacity-constrained conserved flow accounting across all ranked paths
    flow_summary: FlowAttributionSummary = allocate_conserved_flow(
        scored_paths,
        config.anchor_amount_paise,
    )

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
        convergent_origins=convergent_origins,
        flow_summary=flow_summary,
        metrics=InvestigationMetrics(
            elapsed_ms=elapsed_ms,
            nodes_expanded=nodes_expanded,
            edges_scanned=edges_scanned,
        ),
    )
