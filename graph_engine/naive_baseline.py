"""Unbounded Naive Reverse BFS baseline for scientific benchmark comparison."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence

from graph_engine.models import InvestigationConfig
from graph_engine.repository import GraphRepository


@dataclass(slots=True)
class NaiveBFSResult:
    """Result and telemetry from the unpruned Naive Reverse BFS baseline."""

    suspect_hash: str
    elapsed_ms: float
    nodes_expanded: int
    edges_scanned: int
    paths_found: int
    hit_safety_cap: bool
    target_chain_recovered: bool = False
    paths: list[tuple[str, ...]] = field(default_factory=list)

    def contains_chain(self, expected_utrs: Sequence[str]) -> bool:
        """Return True if the exact chronological UTR chain was recovered."""
        target = tuple(expected_utrs)
        return self.target_chain_recovered or (target in self.paths)

    def to_dict(self) -> dict[str, Any]:
        return {
            "suspect_hash": self.suspect_hash,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "nodes_expanded": self.nodes_expanded,
            "edges_scanned": self.edges_scanned,
            "paths_found": self.paths_found,
            "hit_safety_cap": self.hit_safety_cap,
            "target_chain_recovered": self.target_chain_recovered,
        }


def naive_reverse_bfs(
    repo: GraphRepository,
    config: InvestigationConfig,
    *,
    max_nodes_expanded: int = 50_000,
    max_paths_stored: int = 50_000,
    target_chain_utrs: Sequence[str] | None = None,
) -> NaiveBFSResult:
    """Unbounded reverse BFS without Beam Search pruning, scoring, or supernode cutoffs.

    Applies an explicit safety ceiling (`max_nodes_expanded`) so benchmarks on dense
    graphs with supernodes terminate cleanly and report `hit_safety_cap=True`.
    """
    t_start = time.perf_counter()

    target_tuple = tuple(target_chain_utrs) if target_chain_utrs is not None else None
    target_chain_recovered = False

    # Queue state: (current_node, last_tx_time_ms, depth, utrs_rev, path_nodes)
    queue: deque[tuple[str, int, int, tuple[str, ...], frozenset[str]]] = deque()
    queue.append(
        (
            config.suspect_hash,
            config.anchor_time_ms,
            0,
            (),
            frozenset({config.suspect_hash}),
        )
    )

    nodes_expanded = 0
    edges_scanned = 0
    paths_found = 0
    hit_safety_cap = False
    stored_paths: list[tuple[str, ...]] = []

    def _record_path(utrs_rev: tuple[str, ...]) -> None:
        nonlocal paths_found, target_chain_recovered
        chrono = tuple(reversed(utrs_rev))
        paths_found += 1
        if target_tuple is not None and chrono == target_tuple:
            target_chain_recovered = True
        if len(stored_paths) < max_paths_stored:
            stored_paths.append(chrono)

    while queue:
        current_node, last_tx_time_ms, depth, utrs_rev, path_nodes = queue.popleft()

        if depth >= config.max_depth:
            if utrs_rev:
                _record_path(utrs_rev)
            continue

        if nodes_expanded >= max_nodes_expanded:
            hit_safety_cap = True
            break

        nodes_expanded += 1
        start_ms = last_tx_time_ms - config.lookback_window_ms
        end_ms = last_tx_time_ms + config.clock_skew_buffer_ms

        incoming = repo.get_incoming_edges(current_node, start_ms, end_ms)
        edges_scanned += len(incoming)

        expanded_any = False
        for edge in incoming:
            if edge.utr_id in utrs_rev or edge.from_hash in path_nodes:
                continue
            expanded_any = True
            next_utrs_rev = utrs_rev + (edge.utr_id,)
            next_depth = depth + 1
            if next_depth >= config.max_depth:
                _record_path(next_utrs_rev)
            else:
                queue.append(
                    (
                        edge.from_hash,
                        edge.timestamp_ms,
                        next_depth,
                        next_utrs_rev,
                        path_nodes | {edge.from_hash},
                    )
                )

        if not expanded_any and utrs_rev:
            _record_path(utrs_rev)

    elapsed_ms = (time.perf_counter() - t_start) * 1000.0
    return NaiveBFSResult(
        suspect_hash=config.suspect_hash,
        elapsed_ms=elapsed_ms,
        nodes_expanded=nodes_expanded,
        edges_scanned=edges_scanned,
        paths_found=paths_found,
        hit_safety_cap=hit_safety_cap,
        target_chain_recovered=target_chain_recovered,
        paths=stored_paths,
    )
