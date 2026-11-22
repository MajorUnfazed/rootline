"""Shared data models and output contracts for the Headwater Temporal Graph Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

VALID_CHANNELS: frozenset[str] = frozenset(
    {"UPI", "IMPS", "NEFT", "ATM_OUT", "COUNTER"}
)
CASH_BREAK_CHANNELS: frozenset[str] = frozenset({"ATM_OUT", "COUNTER"})
VALID_NODE_STATUSES: frozenset[str] = frozenset(
    {"CLEAN", "WATCHLIST", "FLAGGED_MULE"}
)


@dataclass(frozen=True, slots=True)
class TransactionEdge:
    """Single directed interbank transaction edge (privacy-blind)."""

    utr_id: str
    from_hash: str
    to_hash: str
    amount_paise: int
    timestamp_ms: int
    channel: str
    origin_bank_id: str
    encrypted_provenance: bytes = b""

    def __post_init__(self) -> None:
        if self.channel not in VALID_CHANNELS:
            raise ValueError(
                f"Invalid channel {self.channel!r}; expected one of {sorted(VALID_CHANNELS)}"
            )
        if self.amount_paise < 0:
            raise ValueError(f"amount_paise must be non-negative, got {self.amount_paise}")


@dataclass(frozen=True, slots=True)
class RelationshipEdge:
    """Aggregated historical relationship metadata between two account hashes."""

    from_hash: str
    to_hash: str
    tx_count: int
    first_seen_ms: int
    last_seen_ms: int
    total_volume_paise: int


@dataclass(frozen=True, slots=True)
class NodeProfile:
    """Structural profile and supernode classification for an account hash."""

    account_hash: str
    bank_id: str
    in_degree_7d: int
    out_degree_7d: int
    is_supernode: bool
    status: str = "CLEAN"

    def __post_init__(self) -> None:
        if self.status not in VALID_NODE_STATUSES:
            raise ValueError(
                f"Invalid status {self.status!r}; expected one of {sorted(VALID_NODE_STATUSES)}"
            )


@dataclass(frozen=True, slots=True)
class InvestigationConfig:
    """Configuration for a reverse temporal graph investigation."""

    suspect_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    lookback_window_ms: int = 72 * 3600 * 1000
    max_depth: int = 5
    beam_width: int = 25
    clock_skew_buffer_ms: int = 10_000
    min_amount_ratio: float = 0.02
    include_dust: bool = False
    cycle_alert_window_ms: int = 24 * 3600 * 1000
    split_recombine_window_ms: int = 2 * 3600 * 1000
    max_results: int = 25
    enable_supernode_cutoff: bool = True

    def __post_init__(self) -> None:
        if not self.suspect_hash:
            raise ValueError("suspect_hash must be non-empty")
        if self.anchor_amount_paise <= 0:
            raise ValueError("anchor_amount_paise must be positive")
        if self.lookback_window_ms < 0:
            raise ValueError("lookback_window_ms must be non-negative")
        if self.max_depth < 1:
            raise ValueError("max_depth must be at least 1")
        if self.beam_width < 1:
            raise ValueError("beam_width must be at least 1")
        if self.clock_skew_buffer_ms < 0:
            raise ValueError("clock_skew_buffer_ms must be non-negative")
        if not (0.0 <= self.min_amount_ratio <= 1.0):
            raise ValueError("min_amount_ratio must be within [0.0, 1.0]")
        if self.cycle_alert_window_ms < 0:
            raise ValueError("cycle_alert_window_ms must be non-negative")
        if self.split_recombine_window_ms < 0:
            raise ValueError("split_recombine_window_ms must be non-negative")
        if self.max_results < 1:
            raise ValueError("max_results must be at least 1")


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    """Itemized hop scoring breakdown."""

    time: float
    amount: float
    cold_edge: float

    def to_dict(self) -> dict[str, float]:
        return {
            "time": round(self.time, 4),
            "amount": round(self.amount, 4),
            "cold_edge": round(self.cold_edge, 4),
        }


@dataclass(frozen=True, slots=True)
class ScoredEdge:
    """Single hop within a traced upstream path with opaque provenance status."""

    utr_id: str
    from_hash: str
    to_hash: str
    amount_paise: int
    timestamp_ms: int
    channel: str
    origin_bank_id: str
    provenance_locked: bool
    hop_score: float
    score_breakdown: ScoreBreakdown

    def to_dict(self) -> dict[str, Any]:
        return {
            "utr_id": self.utr_id,
            "from_hash": self.from_hash,
            "to_hash": self.to_hash,
            "amount_paise": self.amount_paise,
            "timestamp_ms": self.timestamp_ms,
            "channel": self.channel,
            "origin_bank_id": self.origin_bank_id,
            "provenance_locked": self.provenance_locked,
            "hop_score": round(self.hop_score, 4),
            "score_breakdown": self.score_breakdown.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class ScoredPath:
    """Ranked candidate upstream funding path ordered chronologically from origin to suspect."""

    path_id: str
    confidence: float
    flags: list[str]
    edges: list[ScoredEdge]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path_id": self.path_id,
            "confidence": round(self.confidence, 4),
            "flags": list(self.flags),
            "edges": [edge.to_dict() for edge in self.edges],
        }


@dataclass(frozen=True, slots=True)
class CycleDetection:
    """Metadata describing a round-tripping cycle closed within the alert window."""

    cycle_nodes: tuple[str, ...]
    utr_ids: tuple[str, ...]
    duration_ms: int
    closing_utr_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_nodes": list(self.cycle_nodes),
            "utr_ids": list(self.utr_ids),
            "duration_ms": self.duration_ms,
            "closing_utr_id": self.closing_utr_id,
        }


@dataclass(frozen=True, slots=True)
class ConvergentOrigin:
    """Consolidated scatter-gather diamond attribution across multiple converging paths."""

    origin_hash: str
    origin_bank_id: str
    path_ids: tuple[str, ...]
    distinct_intermediaries: tuple[str, ...]
    total_attributed_paise: int
    attribution_ratio: float
    combined_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_hash": self.origin_hash,
            "origin_bank_id": self.origin_bank_id,
            "path_ids": list(self.path_ids),
            "distinct_intermediaries": list(self.distinct_intermediaries),
            "total_attributed_paise": self.total_attributed_paise,
            "attribution_ratio": round(self.attribution_ratio, 4),
            "combined_confidence": round(self.combined_confidence, 4),
        }


@dataclass(frozen=True, slots=True)
class InvestigationMetrics:
    """Execution telemetry for an investigation run."""

    elapsed_ms: float
    nodes_expanded: int
    edges_scanned: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "elapsed_ms": round(self.elapsed_ms, 3),
            "nodes_expanded": self.nodes_expanded,
            "edges_scanned": self.edges_scanned,
        }


@dataclass(slots=True)
class InvestigationResult:
    """Top-level investigation output matching the shared API contract."""

    suspect_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    paths: list[ScoredPath] = field(default_factory=list)
    cycles_detected: list[CycleDetection] = field(default_factory=list)
    stopped_supernodes: list[str] = field(default_factory=list)
    metrics: InvestigationMetrics = field(
        default_factory=lambda: InvestigationMetrics(0.0, 0, 0)
    )
    convergent_origins: list[ConvergentOrigin] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "suspect_hash": self.suspect_hash,
            "anchor_time_ms": self.anchor_time_ms,
            "anchor_amount_paise": self.anchor_amount_paise,
            "paths": [path.to_dict() for path in self.paths],
            "cycles_detected": [cycle.to_dict() for cycle in self.cycles_detected],
            "stopped_supernodes": list(self.stopped_supernodes),
            "convergent_origins": [co.to_dict() for co in self.convergent_origins],
            "metrics": self.metrics.to_dict(),
        }
