"""Deterministic hop scoring, relationship familiarity, warm-up defense, and split-recombine detection."""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from graph_engine.models import RelationshipEdge, ScoreBreakdown, TransactionEdge

MS_PER_HOUR: float = 3_600_000.0
MS_PER_DAY: float = 86_400_000.0

# Time decay: rapid pass-through -> ~1.0, multi-day gaps decay smoothly toward 0.15
TIME_DECAY_TAU_MS: float = 6.0 * MS_PER_HOUR
TIME_SCORE_FLOOR: float = 0.15

# Relationship familiarity: brand-new -> 1.0, recurring long-standing -> 0.20
COLD_EDGE_MIN_SCORE: float = 0.20
COLD_EDGE_ELIGIBILITY_THRESHOLD: float = 0.70

# Adversarial account warm-up defense: override familiarity discount on >=10x spikes >= ₹1,000
VOLUME_ANOMALY_RATIO_THRESHOLD: float = 10.0
VOLUME_ANOMALY_MIN_PAISE: int = 100_000  # ₹1,000 minimum guard
VOLUME_ANOMALY_FLOOR_SCORE: float = 0.85

# Geometric mean weights across (time, amount, cold_edge)
WEIGHT_TIME: float = 0.30
WEIGHT_AMOUNT: float = 0.35
WEIGHT_COLD_EDGE: float = 0.35

# Gentle per-hop decay so deeper noisy chains cannot artificially beat tight chains
DEPTH_DECAY: float = 0.985

# Split & recombine parameters (strictly bounded for sub-supernode flood resilience)
SPLIT_MIN_LEGS: int = 2
SPLIT_MAX_LEGS: int = 6
SPLIT_LOW_RATIO: float = 0.85
SPLIT_HIGH_RATIO: float = 1.15
SPLIT_MAX_CANDIDATES: int = 28
SPLIT_MAX_SEARCH_STEPS: int = 2_500

_EPSILON: float = 1e-6


def compute_time_score(
    last_tx_time_ms: int,
    edge_timestamp_ms: int,
    tau_ms: float = TIME_DECAY_TAU_MS,
) -> float:
    """Exponential decay based on delta_t = max(0, last_tx_time_ms - edge_timestamp_ms)."""
    delta_t = max(0, last_tx_time_ms - edge_timestamp_ms)
    if delta_t == 0:
        return 1.0
    decay = math.exp(-delta_t / tau_ms)
    return TIME_SCORE_FLOOR + (1.0 - TIME_SCORE_FLOOR) * decay


def compute_amount_score(
    edge_amount_paise: int,
    target_amount_paise: int,
) -> float:
    """Normalized amount overlap score in [0.0, 1.0].

    Closely matching transfers (including 0%-10% fee skimming in either direction)
    score in [0.92, 1.0]. Larger mismatches decay smoothly toward 0.0.
    """
    if edge_amount_paise <= 0 or target_amount_paise <= 0:
        return 0.0

    smaller = min(edge_amount_paise, target_amount_paise)
    larger = max(edge_amount_paise, target_amount_paise)
    symmetry = smaller / larger  # in (0.0, 1.0]

    if symmetry >= 0.90:
        return 0.92 + 0.08 * ((symmetry - 0.90) / 0.10)

    return 0.92 * ((symmetry / 0.90) ** 1.35)


def evaluate_cold_edge(
    relationship: RelationshipEdge | None,
    reference_time_ms: int,
    edge_amount_paise: int | None = None,
) -> tuple[float, bool]:
    """Evaluate relationship unfamiliarity and detect adversarial warm-up volume spikes.

    Returns `(cold_edge_score, is_volume_anomaly)`:
    - Brand-new cold edges (`relationship is None` or `tx_count <= 1`) return `(1.0, False)`.
    - Recurring, long-standing relationships (`tx_count >= 5`, age >= 30d) normally
      decay down to `0.20`.
    - Adversarial warm-up defense: if `tx_count >= 2`, `total_volume_paise > 0`,
      `edge_amount_paise >= 100_000` (₹1,000), and `edge_amount_paise >= 10.0 * avg_tx_paise`,
      the familiarity discount is overridden and `cold_edge_score` is floored at >= 0.85
      (scaling with spike magnitude up to 1.0), returning `is_volume_anomaly=True`.
    """
    if relationship is None or relationship.tx_count <= 1:
        return 1.0, False

    freq_factor = min(1.0, max(0.0, (relationship.tx_count - 1) / 4.0))
    age_days = max(0.0, (reference_time_ms - relationship.first_seen_ms) / MS_PER_DAY)
    age_factor = min(1.0, age_days / 30.0)

    familiarity = 0.20 * freq_factor + 0.80 * (freq_factor * age_factor)
    base_score = max(COLD_EDGE_MIN_SCORE, min(1.0, 1.0 - (1.0 - COLD_EDGE_MIN_SCORE) * familiarity))

    # Adversarial warm-up check: detect massive volume jumps over tiny historical transfers.
    if (
        edge_amount_paise is not None
        and edge_amount_paise >= VOLUME_ANOMALY_MIN_PAISE
        and relationship.total_volume_paise > 0
    ):
        avg_tx_paise = relationship.total_volume_paise / relationship.tx_count
        effective_avg_paise = avg_tx_paise

        # Handle cumulative relationship aggregates where the current transaction
        # at `reference_time_ms` has already been folded into total_volume_paise and tx_count.
        if (
            relationship.last_seen_ms == reference_time_ms
            and relationship.total_volume_paise > edge_amount_paise
        ):
            prior_avg_paise = (
                relationship.total_volume_paise - edge_amount_paise
            ) / (relationship.tx_count - 1)
            if prior_avg_paise > 0:
                effective_avg_paise = min(effective_avg_paise, prior_avg_paise)

        if (
            effective_avg_paise > 0
            and edge_amount_paise >= VOLUME_ANOMALY_RATIO_THRESHOLD * effective_avg_paise
        ):
            spike_ratio = edge_amount_paise / effective_avg_paise
            spike_floor = min(
                1.0,
                VOLUME_ANOMALY_FLOOR_SCORE + 0.075 * max(0.0, math.log10(spike_ratio) - 1.0),
            )
            return max(base_score, spike_floor), True

    return base_score, False


def compute_cold_edge_score(
    relationship: RelationshipEdge | None,
    reference_time_ms: int,
    *,
    edge_amount_paise: int | None = None,
) -> float:
    """Score unfamiliarity of (from_hash -> to_hash) in [0.20, 1.0].

    Backward-compatible wrapper around `evaluate_cold_edge`. Pass `edge_amount_paise`
    to enable the adversarial warm-up volume-spike override.
    """
    score, _ = evaluate_cold_edge(relationship, reference_time_ms, edge_amount_paise)
    return score


def compute_hop_score(
    time_score: float,
    amount_score: float,
    cold_edge_score: float,
) -> float:
    """Weighted geometric mean of normalized hop features in [0.0, 1.0]."""
    t = max(_EPSILON, min(1.0, time_score))
    a = max(_EPSILON, min(1.0, amount_score))
    c = max(_EPSILON, min(1.0, cold_edge_score))
    return (t**WEIGHT_TIME) * (a**WEIGHT_AMOUNT) * (c**WEIGHT_COLD_EDGE)


def compute_path_confidence(log_hop_sum: float, depth: int) -> float:
    """Combine hop scores via geometric mean with gentle depth decay."""
    if depth <= 0:
        return 0.0
    geom_mean = math.exp(log_hop_sum / depth)
    return min(1.0, max(0.0, geom_mean * (DEPTH_DECAY ** (depth - 1))))


def score_hop(
    edge: TransactionEdge,
    last_tx_time_ms: int,
    target_amount_paise: int,
    cold_edge_score: float,
    boosted_amount_score: float | None = None,
) -> tuple[float, ScoreBreakdown]:
    """Compute both overall hop score and itemized breakdown for a single edge."""
    time_s = compute_time_score(last_tx_time_ms, edge.timestamp_ms)
    amount_s = (
        boosted_amount_score
        if boosted_amount_score is not None
        else compute_amount_score(edge.amount_paise, target_amount_paise)
    )
    hop_s = compute_hop_score(time_s, amount_s, cold_edge_score)
    return hop_s, ScoreBreakdown(time=time_s, amount=amount_s, cold_edge=cold_edge_score)


def _select_bounded_split_pool(
    eligible: list[tuple[TransactionEdge, float, float, float]],
    max_candidates: int,
) -> list[tuple[TransactionEdge, float, float, float]]:
    """Select up to `max_candidates` highest-signal edges balancing recency and amount proximity.

    Each tuple is `(edge, cold_score, time_score, amount_score)`. Taking top slices by
    amount proximity and recency before filling remaining slots by combined signal protects
    against both rapid dust-flooding and large stale-flooding on sub-supernode accounts.
    """
    if len(eligible) <= max_candidates:
        return eligible

    half_quota = max_candidates // 2
    by_amount = sorted(
        eligible,
        key=lambda item: (-item[3], -item[2], -item[1], item[0].utr_id),
    )
    by_recency = sorted(
        eligible,
        key=lambda item: (-item[2], -item[3], -item[1], item[0].utr_id),
    )
    by_combined = sorted(
        eligible,
        key=lambda item: (
            -(0.45 * item[3] + 0.35 * item[2] + 0.20 * item[1]),
            -item[1],
            item[0].utr_id,
        ),
    )

    selected: list[tuple[TransactionEdge, float, float, float]] = []
    seen_utrs: set[str] = set()

    def _add_from(
        source: list[tuple[TransactionEdge, float, float, float]],
        limit: int,
    ) -> None:
        added = 0
        for item in source:
            if len(selected) >= max_candidates or added >= limit:
                break
            utr = item[0].utr_id
            if utr not in seen_utrs:
                seen_utrs.add(utr)
                selected.append(item)
                added += 1

    _add_from(by_amount, half_quota)
    _add_from(by_recency, half_quota)
    _add_from(by_combined, max_candidates)
    return selected


def detect_split_recombine(
    candidates: Sequence[TransactionEdge],
    cold_scores: Mapping[str, float],
    last_tx_time_ms: int,
    target_amount_paise: int,
    split_window_ms: int,
    clock_skew_buffer_ms: int,
) -> dict[str, float]:
    """Detect fan-in / smurfing clusters of 2-6 cold incoming edges summing to 85%-115% of target.

    Strictly bounds both the candidate pool (`SPLIT_MAX_CANDIDATES = 28`) and branch-and-bound
    recursion steps (`SPLIT_MAX_SEARCH_STEPS = 2_500`) to prevent latency spikes on
    sub-supernode accounts receiving hundreds of incoming transfers in a short window.

    Returns a mapping `{utr_id: boosted_amount_score}` for the matched split legs,
    or an empty dict if a credible single edge already explains `target_amount_paise`
    or no qualifying cold split cluster exists.
    """
    if target_amount_paise <= 0 or len(candidates) < SPLIT_MIN_LEGS:
        return {}

    low_bound = int(math.floor(SPLIT_LOW_RATIO * target_amount_paise))
    high_bound = int(math.ceil(SPLIT_HIGH_RATIO * target_amount_paise))
    window_start = last_tx_time_ms - split_window_ms
    window_end = last_tx_time_ms + clock_skew_buffer_ms

    # If a credible single incoming edge already matches the target amount
    # (either within the tight sub-window or as a cold match in the lookback window),
    # do not trigger split-recombine boosting.
    for edge in candidates:
        if low_bound <= edge.amount_paise <= high_bound:
            in_subwindow = window_start <= edge.timestamp_ms <= window_end
            is_cold = cold_scores.get(edge.utr_id, 1.0) >= COLD_EDGE_ELIGIBILITY_THRESHOLD
            if in_subwindow or is_cold:
                return {}

    # Collect cold / low-familiarity sub-target legs inside the tight aggregation window.
    eligible: list[tuple[TransactionEdge, float, float, float]] = []
    for edge in candidates:
        if not (window_start <= edge.timestamp_ms <= window_end):
            continue
        if edge.amount_paise <= 0 or edge.amount_paise >= low_bound:
            continue
        cold_s = cold_scores.get(edge.utr_id, 1.0)
        if cold_s < COLD_EDGE_ELIGIBILITY_THRESHOLD:
            continue
        time_s = compute_time_score(last_tx_time_ms, edge.timestamp_ms)
        amt_s = compute_amount_score(edge.amount_paise, target_amount_paise)
        eligible.append((edge, cold_s, time_s, amt_s))

    if len(eligible) < SPLIT_MIN_LEGS:
        return {}

    # Cap pool deterministically for sub-supernode flood resilience,
    # then sort descending by amount for tight branch-and-bound pruning.
    eligible = _select_bounded_split_pool(eligible, SPLIT_MAX_CANDIDATES)
    eligible.sort(
        key=lambda item: (-item[0].amount_paise, -item[2], -item[1], item[0].utr_id)
    )

    n = len(eligible)
    amounts = [item[0].amount_paise for item in eligible]

    # Quick feasibility check using top SPLIT_MAX_LEGS largest legs.
    if sum(amounts[:SPLIT_MAX_LEGS]) < low_bound:
        return {}

    prefix_sums = [0] * (n + 1)
    for i, amt in enumerate(amounts):
        prefix_sums[i + 1] = prefix_sums[i] + amt

    best_indices: tuple[int, ...] | None = None
    best_rank: tuple[float, float, int, int] | None = None
    steps = 0

    chosen: list[int] = []

    def _search(start_idx: int, running_sum: int) -> None:
        nonlocal best_indices, best_rank, steps
        if steps >= SPLIT_MAX_SEARCH_STEPS:
            return

        k = len(chosen)
        if k >= SPLIT_MIN_LEGS and low_bound <= running_sum <= high_bound:
            rel_err = abs(running_sum - target_amount_paise) / target_amount_paise
            mean_cold = sum(eligible[i][1] for i in chosen) / k
            timestamps = [eligible[i][0].timestamp_ms for i in chosen]
            span_ms = max(timestamps) - min(timestamps)
            # Lower rank tuple is better: smaller amount error, colder legs, tighter time span, fewer legs
            rank = (round(rel_err, 6), -round(mean_cold, 4), span_ms, k)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_indices = tuple(chosen)

        if k >= SPLIT_MAX_LEGS or start_idx >= n:
            return

        slots_left = SPLIT_MAX_LEGS - k
        max_possible = running_sum + (
            prefix_sums[min(n, start_idx + slots_left)] - prefix_sums[start_idx]
        )
        if max_possible < low_bound:
            return

        for idx in range(start_idx, n):
            steps += 1
            if steps >= SPLIT_MAX_SEARCH_STEPS:
                return

            next_sum = running_sum + amounts[idx]
            if next_sum > high_bound:
                continue

            rem_slots = slots_left - 1
            if next_sum < low_bound:
                if rem_slots == 0:
                    continue
                upper = next_sum + (
                    prefix_sums[min(n, idx + 1 + rem_slots)] - prefix_sums[idx + 1]
                )
                if upper < low_bound:
                    # Because `amounts` is sorted descending, no later idx can reach low_bound.
                    break

            chosen.append(idx)
            _search(idx + 1, next_sum)
            chosen.pop()

    _search(0, 0)

    if best_indices is None:
        return {}

    cluster_sum = sum(amounts[i] for i in best_indices)
    smaller = min(cluster_sum, target_amount_paise)
    larger = max(cluster_sum, target_amount_paise)
    cluster_symmetry = smaller / larger  # in [0.85, 1.0]

    # Map cluster match quality in [0.85, 1.0] to boosted amount_score in [0.782, 0.920]
    cluster_quality = 0.85 + 0.15 * max(0.0, (cluster_symmetry - 0.85) / 0.15)
    target_boost = 0.92 * cluster_quality

    boost_map: dict[str, float] = {}
    for idx in best_indices:
        edge = eligible[idx][0]
        base_score = compute_amount_score(edge.amount_paise, target_amount_paise)
        boost_map[edge.utr_id] = max(base_score, target_boost)

    return boost_map
