import { useEffect, useMemo } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Handle,
  Position,
  MarkerType,
  useReactFlow,
  type Node,
  type Edge,
  type NodeProps,
} from "@xyflow/react";
import type {
  CycleDetection,
  HiddenSibling,
  ScoredPath,
  UnmaskItemResult,
} from "../../types/api";
import { formatINRCompact, shortHash } from "../../utils/format";

type LineageNodeVariant =
  | "origin"
  | "hot"
  | "relay"
  | "terminal"
  | "sibling"
  | "supernode";

interface LineageNodeData extends Record<string, unknown> {
  label: string;
  sublabel?: string;
  variant: LineageNodeVariant;
  badge?: string;
}

function LineageNode({ data }: NodeProps<Node<LineageNodeData>>) {
  const variantStyles: Record<LineageNodeVariant, string> = {
    origin: "bg-white border-slate-300 text-[#0F172A]",
    hot: "bg-[#FFF1F2] border-[#E11D48] text-[#BE123C] ring-1 ring-[#FDA4AF]/40",
    relay: "bg-white border-[#F43F5E]/60 text-[#0F172A]",
    terminal: "bg-[#0F172A] border-[#0F172A] text-white shadow-md",
    sibling:
      "bg-[#EEF2FF] border-dashed border-[#4F46E5] text-[#4338CA] border-[1.5px]",
    supernode: "bg-slate-50 border-slate-300 text-slate-600",
  };

  return (
    <div
      className={`min-w-[134px] max-w-[178px] rounded-xl border px-3.5 py-2.5 text-center shadow-[0_1px_2px_rgba(15,23,42,0.05)] transition-all ${
        variantStyles[data.variant]
      }`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!w-2 !h-2 !bg-transparent !border-0"
      />
      <div className="text-[12.5px] font-semibold leading-tight truncate">
        {data.label}
      </div>
      {data.sublabel && (
        <div
          className={`mt-0.5 text-[10.5px] truncate font-mono-tabular ${
            data.variant === "terminal"
              ? "text-slate-300"
              : data.variant === "hot"
              ? "text-[#BE123C]/80"
              : data.variant === "sibling"
              ? "text-[#4338CA]/80"
              : "text-slate-400"
          }`}
        >
          {data.sublabel}
        </div>
      )}
      {data.badge && (
        <div className="mt-1 inline-block rounded bg-amber-100 px-1.5 py-0.5 text-[9.5px] font-bold uppercase tracking-wider text-amber-800">
          {data.badge}
        </div>
      )}
      <Handle
        type="source"
        position={Position.Right}
        className="!w-2 !h-2 !bg-transparent !border-0"
      />
      <Handle
        type="source"
        id="bottom"
        position={Position.Bottom}
        className="!w-2 !h-2 !bg-transparent !border-0"
      />
      <Handle
        type="target"
        id="top"
        position={Position.Top}
        className="!w-2 !h-2 !bg-transparent !border-0"
      />
    </div>
  );
}

const nodeTypes = {
  lineage: LineageNode,
};

interface LineageGraphProps {
  title: string;
  paths: ScoredPath[];
  activePathIndex: number;
  hiddenSiblings: HiddenSibling[];
  stoppedSupernodes: string[];
  cyclesDetected: CycleDetection[];
  suspectHash: string;
  unmaskedByUtr: Record<string, UnmaskItemResult>;
  selectedUtr: string | null;
  onSelectUtr: (utrId: string) => void;
  showAllPaths?: boolean;
}

function LineageGraphInner({
  title,
  paths,
  activePathIndex,
  hiddenSiblings,
  stoppedSupernodes,
  cyclesDetected,
  suspectHash,
  unmaskedByUtr,
  selectedUtr,
  onSelectUtr,
  showAllPaths = false,
}: LineageGraphProps) {
  const { zoomIn, zoomOut, fitView } = useReactFlow();

  const { nodes, edges } = useMemo(() => {
    const builtNodes: Node<LineageNodeData>[] = [];
    const builtEdges: Edge[] = [];

    if (paths.length === 0) {
      return { nodes: builtNodes, edges: builtEdges };
    }

    // Decide which paths to display: for multi-leg scenarios (like Split & Recombine),
    // show up to 4 top paths together so the diamond / convergence is visible.
    const pathsToRender =
      showAllPaths || paths.length > 1
        ? paths.slice(0, 4)
        : [paths[Math.min(activePathIndex, paths.length - 1)]];

    const primaryPath = paths[Math.min(activePathIndex, paths.length - 1)];
    const primaryEdgeUtrs = new Set(primaryPath.edges.map((e) => e.utr_id));

    // Map any unmasked provenance to its sender node hash
    const unmaskedOriginByHash = new Map<
      string,
      { branch: string; district: string }
    >();
    for (const path of pathsToRender) {
      for (const edge of path.edges) {
        const um = unmaskedByUtr[edge.utr_id];
        if (um && um.status === "UNMASKED" && um.decrypted_provenance) {
          unmaskedOriginByHash.set(edge.from_hash, {
            branch: um.decrypted_provenance.home_branch_code,
            district: um.decrypted_provenance.branch_district,
          });
        }
      }
    }

    // Compute longest hop column (rank) per node for crisp left-to-right layout
    const nodeCol = new Map<string, number>();
    const nodeBank = new Map<string, string>();
    const edgeByUtr = new Map<string, ScoredPath["edges"][number]>();

    for (const path of pathsToRender) {
      path.edges.forEach((edge, idx) => {
        edgeByUtr.set(edge.utr_id, edge);
        nodeBank.set(edge.from_hash, edge.origin_bank_id);
        const prevFrom = nodeCol.get(edge.from_hash);
        if (prevFrom === undefined || idx > prevFrom) {
          nodeCol.set(edge.from_hash, idx);
        }
        const prevTo = nodeCol.get(edge.to_hash);
        if (prevTo === undefined || idx + 1 > prevTo) {
          nodeCol.set(edge.to_hash, idx + 1);
        }
      });
    }

    // Push terminal suspect hash to rightmost column
    const maxCol = Math.max(1, ...Array.from(nodeCol.values()));
    if (nodeCol.has(suspectHash)) {
      nodeCol.set(suspectHash, maxCol);
    }

    // Group nodes by column to assign vertical lanes cleanly
    const cols = new Map<number, string[]>();
    for (const [hash, col] of nodeCol.entries()) {
      const list = cols.get(col) ?? [];
      list.push(hash);
      cols.set(col, list);
    }

    const X_STEP = 185;
    const Y_CENTER = 155;
    const Y_GAP = 86;

    // Assign readable mule/origin labels
    let relayCounter = 1;
    const posByHash = new Map<string, { x: number; y: number }>();

    const sortedCols = Array.from(cols.keys()).sort((a, b) => a - b);
    for (const col of sortedCols) {
      const hashes = cols.get(col) ?? [];
      const totalH = (hashes.length - 1) * Y_GAP;
      hashes.forEach((hash, rowIdx) => {
        const x = 32 + col * X_STEP;
        const y = Y_CENTER - totalH / 2 + rowIdx * Y_GAP;
        posByHash.set(hash, { x, y });

        const unmaskedInfo = unmaskedOriginByHash.get(hash);
        const isTerminal = hash === suspectHash;
        const isSupernode = stoppedSupernodes.includes(hash);
        const isOrigin = col === 0 && !isTerminal;

        let variant: LineageNodeVariant = "relay";
        let label = `Mule M-${String(relayCounter).padStart(2, "0")}`;
        let sublabel = `${nodeBank.get(hash) ?? "CONSORTIUM"} · ${shortHash(hash, 4, 4)}`;
        let badge: string | undefined;

        if (isTerminal) {
          variant = "terminal";
          label = "Suspect / Cash-out";
          sublabel = shortHash(hash, 5, 4);
        } else if (isSupernode) {
          variant = "supernode";
          label = "Merchant Supernode";
          sublabel = shortHash(hash, 4, 4);
          badge = "SUPERNODE HALT";
        } else if (unmaskedInfo) {
          variant = "hot";
          label = unmaskedInfo.branch;
          sublabel = `${unmaskedInfo.district} · Unmasked`;
        } else if (isOrigin) {
          variant = "origin";
          label = `Origin ···${hash.slice(-4)}`;
          sublabel = nodeBank.get(hash) ?? "Origin Bank";
        } else {
          relayCounter += 1;
          variant = "relay";
        }

        builtNodes.push({
          id: hash,
          type: "lineage",
          position: { x, y },
          data: { label, sublabel, variant, badge },
        });
      });
    }

    // Add edges for all rendered paths
    const cycleUtrs = new Set(cyclesDetected.flatMap((c) => c.utr_ids));
    for (const edge of edgeByUtr.values()) {
      const isPrimary = primaryEdgeUtrs.has(edge.utr_id);
      const isSelected = selectedUtr === edge.utr_id;
      const isCycle = cycleUtrs.has(edge.utr_id);
      const isHotEdge =
        isPrimary || unmaskedByUtr[edge.utr_id]?.status === "UNMASKED";

      const strokeColor = isSelected
        ? "#5B4FE9"
        : isCycle
        ? "#D97706"
        : isHotEdge
        ? "#E11D48"
        : "#94A3B8";

      builtEdges.push({
        id: edge.utr_id,
        source: edge.from_hash,
        target: edge.to_hash,
        type: pathsToRender.length > 1 ? "smoothstep" : "default",
        label: formatINRCompact(edge.amount_paise),
        labelStyle: {
          fill: isHotEdge ? "#BE123C" : "#475569",
          fontSize: 11,
          fontWeight: 600,
          fontFamily: "JetBrains Mono, monospace",
        },
        labelBgStyle: {
          fill: "#FFFFFF",
          fillOpacity: 0.92,
        },
        labelBgPadding: [4, 2],
        style: {
          stroke: strokeColor,
          strokeWidth: isSelected ? 3 : isHotEdge ? 2.2 : 1.5,
        },
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: strokeColor,
          width: 15,
          height: 15,
        },
        data: { utr_id: edge.utr_id },
      });
    }

    // Add Hidden Sibling Accomplice nodes (e.g. K1 · hidden sibling) with curved dashed indigo edge
    hiddenSiblings.slice(0, 3).forEach((sib, idx) => {
      const relayPos = posByHash.get(sib.middleman_hash) ?? {
        x: 230,
        y: Y_CENTER,
      };
      const sibNodeId = `sib-${sib.sibling_hash}`;
      const sibX = relayPos.x + 190 + idx * 40;
      const sibY = Y_CENTER + 125 + idx * 72;

      builtNodes.push({
        id: sibNodeId,
        type: "lineage",
        position: { x: sibX, y: sibY },
        data: {
          label: `K${idx + 1} · hidden sibling`,
          sublabel: `${sib.utr_id} · ${formatINRCompact(sib.amount_paise)}`,
          variant: "sibling",
        },
      });

      builtEdges.push({
        id: `sib-edge-${sib.utr_id}`,
        source: sib.middleman_hash,
        sourceHandle: "bottom",
        target: sibNodeId,
        type: "default",
        animated: true,
        style: {
          stroke: "#4F46E5",
          strokeWidth: 2,
          strokeDasharray: "6 5",
        },
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: "#4F46E5",
          width: 14,
          height: 14,
        },
        data: { utr_id: sib.utr_id },
      });
    });

    // Render any stopped supernodes not already placed in path nodes
    stoppedSupernodes.forEach((snHash, idx) => {
      if (posByHash.has(snHash)) return;
      const snId = `sn-${snHash}`;
      builtNodes.push({
        id: snId,
        type: "lineage",
        position: { x: 260 + idx * 190, y: 24 },
        data: {
          label: "Merchant UPI",
          sublabel: shortHash(snHash, 4, 4),
          variant: "supernode",
          badge: "SUPERNODE HALT",
        },
      });
      if (primaryPath.edges.length > 0) {
        const anchorRelay = primaryPath.edges[Math.min(1, primaryPath.edges.length - 1)].from_hash;
        builtEdges.push({
          id: `sn-edge-${snHash}`,
          source: snId,
          target: anchorRelay,
          style: { stroke: "#CBD5E1", strokeWidth: 1.5 },
        });
      }
    });

    return { nodes: builtNodes, edges: builtEdges };
  }, [
    paths,
    activePathIndex,
    hiddenSiblings,
    stoppedSupernodes,
    cyclesDetected,
    suspectHash,
    unmaskedByUtr,
    selectedUtr,
    showAllPaths,
  ]);

  const unmaskedCount = Object.keys(unmaskedByUtr).length;

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void fitView({ padding: 0.24, duration: 240 });
    }, 140);
    return () => window.clearTimeout(timer);
  }, [nodes.length, edges.length, unmaskedCount, title, fitView]);

  return (
    <div className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
      {/* Header */}
      <div className="px-5 py-3.5 border-b border-slate-100 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <h2 className="text-[14px] font-semibold text-[#0F172A] truncate">
            {title}
          </h2>
          {cyclesDetected.length > 0 && (
            <span className="rounded-md bg-amber-100 px-2 py-0.5 text-[10.5px] font-semibold text-amber-800">
              CYCLE DETECTED ({cyclesDetected.length})
            </span>
          )}
          {stoppedSupernodes.length > 0 && (
            <span className="rounded-md bg-slate-100 px-2 py-0.5 text-[10.5px] font-semibold text-slate-600">
              SUPERNODE PRUNED ({stoppedSupernodes.length})
            </span>
          )}
        </div>

        {/* Zoom / Fit Controls matching mockup */}
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={() => void zoomIn({ duration: 200 })}
            aria-label="Zoom in"
            className="h-7 w-7 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-sm font-medium flex items-center justify-center"
          >
            +
          </button>
          <button
            type="button"
            onClick={() => void zoomOut({ duration: 200 })}
            aria-label="Zoom out"
            className="h-7 w-7 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-sm font-medium flex items-center justify-center"
          >
            −
          </button>
          <button
            type="button"
            onClick={() => void fitView({ padding: 0.22, duration: 220 })}
            className="h-7 rounded-md border border-slate-200 bg-white hover:bg-slate-50 px-2.5 text-xs font-medium text-slate-700"
          >
            Fit
          </button>
        </div>
      </div>

      {/* Interactive React Flow Canvas */}
      <div className="relative h-[310px] w-full bg-white">
        {nodes.length === 0 ? (
          <div className="h-full flex items-center justify-center text-sm text-slate-400">
            No temporal funding paths found within the selected window.
          </div>
        ) : (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            fitView
            fitViewOptions={{ padding: 0.22 }}
            minZoom={0.4}
            maxZoom={1.8}
            nodesDraggable={false}
            nodesConnectable={false}
            onEdgeClick={(_event, edge) => {
              const utr = (edge.data as { utr_id?: string } | undefined)?.utr_id;
              if (utr) onSelectUtr(utr);
            }}
            proOptions={{ hideAttribution: true }}
          />
        )}

        {/* Legend matching mockup */}
        <div className="pointer-events-none absolute bottom-3 left-4 flex items-center gap-4 rounded-lg bg-white/90 px-2.5 py-1 text-[11px] font-medium text-slate-500">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-[2px] w-3 bg-[#E11D48] inline-block" />
            Hot branch / traced chain
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-[2px] w-3 border-t-2 border-dashed border-[#4F46E5] inline-block" />
            Accomplice link (dashed)
          </span>
        </div>
      </div>
    </div>
  );
}

export function LineageGraph(props: LineageGraphProps) {
  return (
    <ReactFlowProvider>
      <LineageGraphInner {...props} />
    </ReactFlowProvider>
  );
}
