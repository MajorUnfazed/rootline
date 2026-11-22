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
    min_expand_hop_score: float = 0.40
    max_states_per_node: int = 5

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
        if not (0.0 <= self.min_expand_hop_score <= 1.0):
            raise ValueError("min_expand_hop_score must be within [0.0, 1.0]")
        if self.max_states_per_node < 1:
            raise ValueError("max_states_per_node must be at least 1")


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
class FlowAttributionSummary:
    """Capacity-constrained conserved flow attribution across ranked paths."""

    total_attributed_paise: int
    unexplained_paise: int
    per_path_attributed_paise: dict[str, int]
    per_origin_attributed_paise: dict[str, int]
    bottleneck_utrs: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_attributed_paise": self.total_attributed_paise,
            "unexplained_paise": self.unexplained_paise,
            "per_path_attributed_paise": dict(self.per_path_attributed_paise),
            "per_origin_attributed_paise": dict(self.per_origin_attributed_paise),
            "bottleneck_utrs": list(self.bottleneck_utrs),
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
    flow_summary: FlowAttributionSummary | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "suspect_hash": self.suspect_hash,
            "anchor_time_ms": self.anchor_time_ms,
            "anchor_amount_paise": self.anchor_amount_paise,
            "paths": [path.to_dict() for path in self.paths],
            "cycles_detected": [cycle.to_dict() for cycle in self.cycles_detected],
            "stopped_supernodes": list(self.stopped_supernodes),
            "convergent_origins": [co.to_dict() for co in self.convergent_origins],
            "flow_summary": (
                self.flow_summary.to_dict() if self.flow_summary is not None else None
            ),
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class ForwardTraceConfig:
    """Configuration for forward contagion tracing from a compromised account."""

    source_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    forward_window_ms: int = 72 * 3600 * 1000
    max_depth: int = 5
    beam_width: int = 25
    clock_skew_buffer_ms: int = 10_000
    min_amount_ratio: float = 0.02
    include_dust: bool = False
    cycle_alert_window_ms: int = 24 * 3600 * 1000
    max_results: int = 25
    enable_supernode_cutoff: bool = True

    def __post_init__(self) -> None:
        if not self.source_hash:
            raise ValueError("source_hash must be non-empty")
        if self.anchor_amount_paise <= 0:
            raise ValueError("anchor_amount_paise must be positive")
        if self.forward_window_ms < 0:
            raise ValueError("forward_window_ms must be non-negative")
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
        if self.max_results < 1:
            raise ValueError("max_results must be at least 1")


@dataclass(frozen=True, slots=True)
class CashOutEndpoint:
    """Terminal physical cash-out endpoint discovered during forward contagion tracing."""

    utr_id: str
    from_hash: str
    to_hash: str
    channel: str
    amount_paise: int
    timestamp_ms: int
    origin_bank_id: str
    path_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "utr_id": self.utr_id,
            "from_hash": self.from_hash,
            "to_hash": self.to_hash,
            "channel": self.channel,
            "amount_paise": self.amount_paise,
            "timestamp_ms": self.timestamp_ms,
            "origin_bank_id": self.origin_bank_id,
            "path_id": self.path_id,
        }


@dataclass(slots=True)
class ForwardTraceResult:
    """Result of forward contagion tracing downstream from a compromised source account."""

    source_hash: str
    anchor_time_ms: int
    anchor_amount_paise: int
    paths: list[ScoredPath] = field(default_factory=list)
    cash_out_endpoints: list[CashOutEndpoint] = field(default_factory=list)
    cycles_detected: list[CycleDetection] = field(default_factory=list)
    stopped_supernodes: list[str] = field(default_factory=list)
    flow_summary: FlowAttributionSummary | None = None
    metrics: InvestigationMetrics = field(
        default_factory=lambda: InvestigationMetrics(0.0, 0, 0)
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_hash": self.source_hash,
            "anchor_time_ms": self.anchor_time_ms,
            "anchor_amount_paise": self.anchor_amount_paise,
            "paths": [path.to_dict() for path in self.paths],
            "cash_out_endpoints": [ep.to_dict() for ep in self.cash_out_endpoints],
            "cycles_detected": [cycle.to_dict() for cycle in self.cycles_detected],
            "stopped_supernodes": list(self.stopped_supernodes),
            "flow_summary": (
                self.flow_summary.to_dict() if self.flow_summary is not None else None
            ),
            "metrics": self.metrics.to_dict(),
        }


@dataclass(slots=True)
class BridgeTraceResult:
    """Result of bidirectional temporal meet-in-the-middle bridge search."""

    source_hash: str
    target_hash: str
    start_time_ms: int
    end_time_ms: int
    amount_paise: int
    bridge_paths: list[ScoredPath] = field(default_factory=list)
    meeting_nodes: list[str] = field(default_factory=list)
    stopped_supernodes: list[str] = field(default_factory=list)
    metrics: InvestigationMetrics = field(
        default_factory=lambda: InvestigationMetrics(0.0, 0, 0)
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_hash": self.source_hash,
            "target_hash": self.target_hash,
            "start_time_ms": self.start_time_ms,
            "end_time_ms": self.end_time_ms,
            "amount_paise": self.amount_paise,
            "bridge_paths": [path.to_dict() for path in self.bridge_paths],
            "meeting_nodes": list(self.meeting_nodes),
            "stopped_supernodes": list(self.stopped_supernodes),
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SharedOrigin:
    """Upstream origin node linked to multiple independent suspects in a campaign."""

    origin_hash: str
    origin_bank_id: str
    suspect_hashes: tuple[str, ...]
    suspect_count: int
    combined_attributed_paise: int
    mean_confidence: float
    path_refs: tuple[tuple[str, str], ...]
    indicative_volume_paise: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_hash": self.origin_hash,
            "origin_bank_id": self.origin_bank_id,
            "suspect_hashes": list(self.suspect_hashes),
            "suspect_count": self.suspect_count,
            "combined_attributed_paise": self.combined_attributed_paise,
            "indicative_volume_paise": self.indicative_volume_paise,
            "mean_confidence": round(self.mean_confidence, 4),
            "path_refs": [{"suspect_hash": s, "path_id": pid} for s, pid in self.path_refs],
        }


@dataclass(frozen=True, slots=True)
class SharedRelay:
    """Intermediate relay mule appearing in paths for multiple suspects in a campaign."""

    relay_hash: str
    suspect_hashes: tuple[str, ...]
    suspect_count: int
    total_pass_through_paise: int
    mean_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "relay_hash": self.relay_hash,
            "suspect_hashes": list(self.suspect_hashes),
            "suspect_count": self.suspect_count,
            "total_pass_through_paise": self.total_pass_through_paise,
            "mean_confidence": round(self.mean_confidence, 4),
        }


@dataclass(frozen=True, slots=True)
class UnifiedCampaignEdge:
    """Deduplicated edge in the fused multi-suspect campaign graph."""

    utr_id: str
    from_hash: str
    to_hash: str
    amount_paise: int
    timestamp_ms: int
    channel: str
    origin_bank_id: str
    provenance_locked: bool
    suspect_hashes: tuple[str, ...]
    max_hop_score: float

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
            "suspect_hashes": list(self.suspect_hashes),
            "max_hop_score": round(self.max_hop_score, 4),
        }


@dataclass(frozen=True, slots=True)
class SuspectSummary:
    """Per-suspect rollup within a fused multi-suspect campaign."""

    suspect_hash: str
    anchor_amount_paise: int
    paths_found: int
    top_confidence: float
    attributed_paise: int
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "suspect_hash": self.suspect_hash,
            "anchor_amount_paise": self.anchor_amount_paise,
            "paths_found": self.paths_found,
            "top_confidence": round(self.top_confidence, 4),
            "attributed_paise": self.attributed_paise,
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


@dataclass(frozen=True, slots=True)
class CampaignMetrics:
    """Aggregate execution and graph coverage telemetry for a multi-suspect campaign."""

    total_elapsed_ms: float
    suspects_investigated: int
    total_unique_nodes: int
    total_unique_edges: int
    total_nodes_expanded: int
    total_edges_scanned: int
    per_suspect_summaries: list[SuspectSummary]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_elapsed_ms": round(self.total_elapsed_ms, 3),
            "suspects_investigated": self.suspects_investigated,
            "total_unique_nodes": self.total_unique_nodes,
            "total_unique_edges": self.total_unique_edges,
            "total_nodes_expanded": self.total_nodes_expanded,
            "total_edges_scanned": self.total_edges_scanned,
            "per_suspect_summaries": [s.to_dict() for s in self.per_suspect_summaries],
        }


@dataclass(slots=True)
class CampaignResult:
    """Fused multi-suspect investigation linking separate complaints into one network view."""

    suspect_hashes: list[str]
    per_suspect_results: dict[str, InvestigationResult] = field(default_factory=dict)
    shared_origins: list[SharedOrigin] = field(default_factory=list)
    shared_relays: list[SharedRelay] = field(default_factory=list)
    unified_edges: list[UnifiedCampaignEdge] = field(default_factory=list)
    stopped_supernodes: list[str] = field(default_factory=list)
    campaign_metrics: CampaignMetrics = field(
        default_factory=lambda: CampaignMetrics(0.0, 0, 0, 0, 0, 0, [])
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "suspect_hashes": list(self.suspect_hashes),
            "shared_origins": [o.to_dict() for o in self.shared_origins],
            "shared_relays": [r.to_dict() for r in self.shared_relays],
            "unified_edges": [e.to_dict() for e in self.unified_edges],
            "stopped_supernodes": list(self.stopped_supernodes),
            "campaign_metrics": self.campaign_metrics.to_dict(),
            "per_suspect_results": {
                k: v.to_dict() for k, v in self.per_suspect_results.items()
            },
        }
