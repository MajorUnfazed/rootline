"""Zero-dependency diagram exporters (Mermaid, Graphviz DOT) and ASCII terminal reports."""

from __future__ import annotations

import re
from typing import Union

from graph_engine.models import (
    CASH_BREAK_CHANNELS,
    BridgeTraceResult,
    CampaignResult,
    ForwardTraceResult,
    InvestigationResult,
    ScoredEdge,
    ScoredPath,
)

ExportableResult = Union[InvestigationResult, ForwardTraceResult, CampaignResult]
ReportableResult = Union[
    InvestigationResult, ForwardTraceResult, CampaignResult, BridgeTraceResult
]

_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9_]")


def _format_inr(amount_paise: int) -> str:
    """Format integer paise as readable Indian Rupee currency string."""
    rupees = amount_paise / 100.0
    if amount_paise % 100 == 0:
        return f"₹{int(rupees):,}"
    return f"₹{rupees:,.2f}"


def _node_id(account_hash: str) -> str:
    """Convert an arbitrary account hash into a safe Mermaid/DOT identifier."""
    sanitized = _NON_ALNUM_RE.sub("_", account_hash)
    if not sanitized or not sanitized[0].isalpha():
        sanitized = f"n_{sanitized}"
    return sanitized


def _escape_label(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _extract_graph_elements(
    result: ExportableResult,
) -> tuple[
    list[tuple[str, str, str, int, str, float]],  # (utr, from, to, amount, channel, score)
    set[str],  # suspects / anchors
    set[str],  # supernodes
    set[str],  # cash_breaks
    set[str],  # highlighted origins (convergent or shared)
]:
    """Extract deduplicated edges and semantic node roles from any supported result type."""
    edges_by_utr: dict[str, tuple[str, str, str, int, str, float]] = {}
    suspects: set[str] = set()
    supernodes: set[str] = set(result.stopped_supernodes)
    cash_breaks: set[str] = set()
    highlighted_origins: set[str] = set()

    if isinstance(result, InvestigationResult):
        suspects.add(result.suspect_hash)
        for co in result.convergent_origins:
            highlighted_origins.add(co.origin_hash)
        for path in result.paths:
            for edge in path.edges:
                if edge.channel in CASH_BREAK_CHANNELS:
                    cash_breaks.add(edge.from_hash)
                existing = edges_by_utr.get(edge.utr_id)
                if existing is None or edge.hop_score > existing[5]:
                    edges_by_utr[edge.utr_id] = (
                        edge.utr_id,
                        edge.from_hash,
                        edge.to_hash,
                        edge.amount_paise,
                        edge.channel,
                        edge.hop_score,
                    )

    elif isinstance(result, ForwardTraceResult):
        suspects.add(result.source_hash)
        for ep in result.cash_out_endpoints:
            cash_breaks.add(ep.to_hash)
        for path in result.paths:
            for edge in path.edges:
                if edge.channel in CASH_BREAK_CHANNELS:
                    cash_breaks.add(edge.to_hash)
                existing = edges_by_utr.get(edge.utr_id)
                if existing is None or edge.hop_score > existing[5]:
                    edges_by_utr[edge.utr_id] = (
                        edge.utr_id,
                        edge.from_hash,
                        edge.to_hash,
                        edge.amount_paise,
                        edge.channel,
                        edge.hop_score,
                    )

    elif isinstance(result, CampaignResult):
        suspects.update(result.suspect_hashes)
        for so in result.shared_origins:
            highlighted_origins.add(so.origin_hash)
        for ue in result.unified_edges:
            if ue.channel in CASH_BREAK_CHANNELS:
                cash_breaks.add(ue.from_hash)
            edges_by_utr[ue.utr_id] = (
                ue.utr_id,
                ue.from_hash,
                ue.to_hash,
                ue.amount_paise,
                ue.channel,
                ue.max_hop_score,
            )

    ordered_edges = sorted(edges_by_utr.values(), key=lambda e: (e[0], e[1], e[2]))
    return ordered_edges, suspects, supernodes, cash_breaks, highlighted_origins


def to_mermaid(result: ExportableResult) -> str:
    """Render an InvestigationResult, ForwardTraceResult, or CampaignResult as Mermaid `flowchart LR`."""
    edges, suspects, supernodes, cash_breaks, highlighted_origins = _extract_graph_elements(result)

    all_nodes: set[str] = set(suspects) | set(supernodes) | set(cash_breaks) | set(highlighted_origins)
    for _utr, src, dst, _amt, _ch, _score in edges:
        all_nodes.add(src)
        all_nodes.add(dst)

    lines: list[str] = [
        "flowchart LR",
        "    classDef suspect fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d;",
        "    classDef supernode fill:#fef3c7,stroke:#d97706,stroke-dasharray: 5 5,color:#78350f;",
        "    classDef cashbreak fill:#ede9fe,stroke:#7c3aed,stroke-width:2px,color:#4c1d95;",
        "    classDef sharedorigin fill:#fce7f3,stroke:#be185d,stroke-width:3px,color:#831843;",
        "    classDef account fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;",
    ]

    for node in sorted(all_nodes):
        nid = _node_id(node)
        safe = _escape_label(node)
        if node in supernodes:
            lines.append(f'    {nid}["{safe} (SUPERNODE)"]')
        elif node in cash_breaks:
            lines.append(f'    {nid}["{safe} (CASH)"]')
        elif node in highlighted_origins:
            lines.append(f'    {nid}["{safe} (SHARED ORIGIN)"]')
        elif node in suspects:
            tag = "SOURCE" if isinstance(result, ForwardTraceResult) else "SUSPECT"
            lines.append(f'    {nid}["{safe} ({tag})"]')
        else:
            lines.append(f'    {nid}["{safe}"]')

    for _utr, src, dst, amt, ch, score in edges:
        label = _escape_label(f"{_format_inr(amt)} {ch} ({score:.2f})")
        lines.append(f'    {_node_id(src)} -->|"{label}"| {_node_id(dst)}')

    # Apply semantic styling classes deterministically
    for node in sorted(all_nodes):
        nid = _node_id(node)
        if node in supernodes:
            lines.append(f"    class {nid} supernode;")
        elif node in cash_breaks:
            lines.append(f"    class {nid} cashbreak;")
        elif node in highlighted_origins:
            lines.append(f"    class {nid} sharedorigin;")
        elif node in suspects:
            lines.append(f"    class {nid} suspect;")
        else:
            lines.append(f"    class {nid} account;")

    return "\n".join(lines)


def to_dot(result: ExportableResult) -> str:
    """Render an InvestigationResult, ForwardTraceResult, or CampaignResult as Graphviz DOT."""
    edges, suspects, supernodes, cash_breaks, highlighted_origins = _extract_graph_elements(result)

    all_nodes: set[str] = set(suspects) | set(supernodes) | set(cash_breaks) | set(highlighted_origins)
    for _utr, src, dst, _amt, _ch, _score in edges:
        all_nodes.add(src)
        all_nodes.add(dst)

    lines: list[str] = [
        "digraph HeadwaterGraph {",
        '    rankdir=LR;',
        '    node [fontname="Helvetica", fontsize=10, style=filled];',
        '    edge [fontname="Helvetica", fontsize=9];',
    ]

    for node in sorted(all_nodes):
        nid = _node_id(node)
        safe = _escape_label(node)
        if node in supernodes:
            lines.append(
                f'    {nid} [label="{safe}\\n(SUPERNODE)", shape=hexagon, style="filled,dashed", fillcolor="#fef3c7", color="#d97706"];'
            )
        elif node in cash_breaks:
            lines.append(
                f'    {nid} [label="{safe}\\n(CASH)", shape=box, fillcolor="#ede9fe", color="#7c3aed"];'
            )
        elif node in highlighted_origins:
            lines.append(
                f'    {nid} [label="{safe}\\n(SHARED ORIGIN)", shape=doubleoctagon, penwidth=2, fillcolor="#fce7f3", color="#be185d"];'
            )
        elif node in suspects:
            tag = "SOURCE" if isinstance(result, ForwardTraceResult) else "SUSPECT"
            lines.append(
                f'    {nid} [label="{safe}\\n({tag})", shape=doublecircle, penwidth=2, fillcolor="#fee2e2", color="#dc2626"];'
            )
        else:
            lines.append(
                f'    {nid} [label="{safe}", shape=ellipse, fillcolor="#eff6ff", color="#2563eb"];'
            )

    for utr, src, dst, amt, ch, score in edges:
        edge_label = _escape_label(f"{_format_inr(amt)}\\n{ch} | {score:.2f} | {utr}")
        lines.append(f'    {_node_id(src)} -> {_node_id(dst)} [label="{edge_label}"];')

    lines.append("}")
    return "\n".join(lines)


def _format_path_chain(edges: list[ScoredEdge]) -> str:
    if not edges:
        return "(empty)"
    parts = [edges[0].from_hash]
    for e in edges:
        parts.append(f"--[{_format_inr(e.amount_paise)} {e.channel}]--> {e.to_hash}")
    return " ".join(parts)


def _format_paths_section(paths: list[ScoredPath]) -> list[str]:
    lines: list[str] = []
    if not paths:
        lines.append("  (no paths found)")
        return lines
    for p in paths:
        flag_str = ", ".join(p.flags) if p.flags else "NONE"
        lines.append(f"  [{p.path_id}] conf={p.confidence:.4f} | flags=[{flag_str}]")
        lines.append(f"       {_format_path_chain(p.edges)}")
    return lines


def format_ascii_report(result: ReportableResult) -> str:
    """Render a clean, readable terminal report for any Headwater trace/campaign result."""
    lines: list[str] = []
    sep = "=" * 86
    thin = "-" * 86

    if isinstance(result, InvestigationResult):
        lines.append(sep)
        lines.append("HEADWATER REVERSE INVESTIGATION REPORT")
        lines.append(sep)
        lines.append(
            f"Suspect: {result.suspect_hash} | Anchor: {_format_inr(result.anchor_amount_paise)} "
            f"@ {result.anchor_time_ms} ms"
        )
        lines.append(
            f"Metrics: {result.metrics.elapsed_ms:.2f} ms | "
            f"nodes_expanded={result.metrics.nodes_expanded} | "
            f"edges_scanned={result.metrics.edges_scanned}"
        )
        lines.append(thin)
        lines.append(f"Ranked Upstream Paths ({len(result.paths)}):")
        lines.extend(_format_paths_section(result.paths))

        if result.flow_summary is not None:
            fs = result.flow_summary
            lines.append(thin)
            lines.append("Conserved Flow Attribution:")
            lines.append(
                f"  Attributed: {_format_inr(fs.total_attributed_paise)} | "
                f"Unexplained: {_format_inr(fs.unexplained_paise)}"
            )
            if fs.per_origin_attributed_paise:
                origins_str = ", ".join(
                    f"{k}: {_format_inr(v)}"
                    for k, v in sorted(
                        fs.per_origin_attributed_paise.items(),
                        key=lambda kv: (-kv[1], kv[0]),
                    )
                )
                lines.append(f"  By Origin:  {origins_str}")
            if fs.bottleneck_utrs:
                lines.append(f"  Bottleneck UTRs (100% saturated): {', '.join(fs.bottleneck_utrs)}")

        if result.convergent_origins:
            lines.append(thin)
            lines.append(f"Convergent Diamond Origins ({len(result.convergent_origins)}):")
            for co in result.convergent_origins:
                lines.append(
                    f"  * {co.origin_hash} ({co.origin_bank_id}) | conf={co.combined_confidence:.4f} | "
                    f"attributed={_format_inr(co.total_attributed_paise)} ({co.attribution_ratio:.1%}) | "
                    f"relays={list(co.distinct_intermediaries)}"
                )

        if result.stopped_supernodes:
            lines.append(thin)
            lines.append(f"Stopped Supernodes: {', '.join(result.stopped_supernodes)}")

        if result.cycles_detected:
            lines.append(thin)
            lines.append(f"Cycles Detected ({len(result.cycles_detected)}):")
            for cyc in result.cycles_detected:
                lines.append(
                    f"  * {' -> '.join(cyc.cycle_nodes)} (duration={cyc.duration_ms} ms)"
                )

        lines.append(sep)
        return "\n".join(lines)

    if isinstance(result, ForwardTraceResult):
        lines.append(sep)
        lines.append("HEADWATER FORWARD CONTAGION REPORT")
        lines.append(sep)
        lines.append(
            f"Source: {result.source_hash} | Anchor: {_format_inr(result.anchor_amount_paise)} "
            f"@ {result.anchor_time_ms} ms"
        )
        lines.append(
            f"Metrics: {result.metrics.elapsed_ms:.2f} ms | "
            f"nodes_expanded={result.metrics.nodes_expanded} | "
            f"edges_scanned={result.metrics.edges_scanned}"
        )
        lines.append(thin)
        lines.append(f"Ranked Downstream Paths ({len(result.paths)}):")
        lines.extend(_format_paths_section(result.paths))

        if result.cash_out_endpoints:
            lines.append(thin)
            lines.append(f"Cash-Out Endpoints ({len(result.cash_out_endpoints)}):")
            for ep in result.cash_out_endpoints:
                lines.append(
                    f"  * [{ep.path_id}] {ep.from_hash} -> {ep.to_hash} "
                    f"({_format_inr(ep.amount_paise)} via {ep.channel}, UTR={ep.utr_id})"
                )

        if result.flow_summary is not None:
            fs = result.flow_summary
            lines.append(thin)
            lines.append(
                f"Conserved Outflow: {_format_inr(fs.total_attributed_paise)} | "
                f"Unallocated: {_format_inr(fs.unexplained_paise)}"
            )

        if result.stopped_supernodes:
            lines.append(thin)
            lines.append(f"Stopped Supernodes: {', '.join(result.stopped_supernodes)}")

        if result.cycles_detected:
            lines.append(thin)
            lines.append(f"Cycles Detected ({len(result.cycles_detected)}):")
            for cyc in result.cycles_detected:
                lines.append(
                    f"  * {' -> '.join(cyc.cycle_nodes)} (duration={cyc.duration_ms} ms)"
                )

        lines.append(sep)
        return "\n".join(lines)

    if isinstance(result, BridgeTraceResult):
        lines.append(sep)
        lines.append("HEADWATER BIDIRECTIONAL BRIDGE REPORT")
        lines.append(sep)
        lines.append(
            f"Bridge: {result.source_hash} -> {result.target_hash} | "
            f"Amount: {_format_inr(result.amount_paise)} | "
            f"Window: [{result.start_time_ms}, {result.end_time_ms}]"
        )
        lines.append(
            f"Metrics: {result.metrics.elapsed_ms:.2f} ms | "
            f"nodes_expanded={result.metrics.nodes_expanded} | "
            f"edges_scanned={result.metrics.edges_scanned} | "
            f"meeting_nodes={result.meeting_nodes}"
        )
        lines.append(thin)
        lines.append(f"Causal Bridge Paths ({len(result.bridge_paths)}):")
        lines.extend(_format_paths_section(result.bridge_paths))
        lines.append(sep)
        return "\n".join(lines)

    # CampaignResult
    cm = result.campaign_metrics
    lines.append(sep)
    lines.append("HEADWATER MULTI-SUSPECT CAMPAIGN FUSION REPORT")
    lines.append(sep)
    lines.append(
        f"Suspects ({cm.suspects_investigated}): {', '.join(result.suspect_hashes)}"
    )
    lines.append(
        f"Campaign Metrics: {cm.total_elapsed_ms:.2f} ms | "
        f"unique_nodes={cm.total_unique_nodes} | unique_edges={cm.total_unique_edges} | "
        f"nodes_expanded={cm.total_nodes_expanded} | edges_scanned={cm.total_edges_scanned}"
    )
    lines.append(thin)
    lines.append(f"Shared Origins ({len(result.shared_origins)}):")
    if not result.shared_origins:
        lines.append("  (none)")
    for so in result.shared_origins:
        lines.append(
            f"  * {so.origin_hash} ({so.origin_bank_id}) -> {so.suspect_count} suspects "
            f"{list(so.suspect_hashes)} | traced={_format_inr(so.indicative_volume_paise)} | "
            f"conserved={_format_inr(so.combined_attributed_paise)} | "
            f"mean_conf={so.mean_confidence:.4f}"
        )

    lines.append(thin)
    lines.append(f"Shared Relay Mules ({len(result.shared_relays)}):")
    if not result.shared_relays:
        lines.append("  (none)")
    for sr in result.shared_relays:
        lines.append(
            f"  * {sr.relay_hash} -> {sr.suspect_count} suspects {list(sr.suspect_hashes)} | "
            f"pass_through={_format_inr(sr.total_pass_through_paise)} | "
            f"mean_conf={sr.mean_confidence:.4f}"
        )

    if result.stopped_supernodes:
        lines.append(thin)
        lines.append(f"Stopped Supernodes: {', '.join(result.stopped_supernodes)}")

    lines.append(thin)
    lines.append("Per-Suspect Summaries:")
    for s in cm.per_suspect_summaries:
        lines.append(
            f"  - {s.suspect_hash}: paths={s.paths_found} | top_conf={s.top_confidence:.4f} | "
            f"attributed={_format_inr(s.attributed_paise)} / {_format_inr(s.anchor_amount_paise)} | "
            f"{s.elapsed_ms:.2f} ms"
        )
    lines.append(sep)
    return "\n".join(lines)
