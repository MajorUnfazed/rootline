import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type {
  BridgeTraceResponse,
  CampaignResponse,
  ForwardTraceResponse,
  HiddenSibling,
  ScoredEdge,
  ScoredPath,
  TraceResponse,
  WorkbenchCase,
} from "../types/api";
import { useWorkbench } from "../context/WorkbenchContext";
import { RiskBadge } from "../components/ui/Badges";
import { LineageGraph } from "../components/graph/LineageGraph";
import { HotBranchCard } from "../components/investigation/HotBranchCard";
import { SiblingAccomplicesCard } from "../components/investigation/SiblingAccomplicesCard";
import { BreakGlassPanel } from "../components/investigation/BreakGlassPanel";
import {
  formatClockTime,
  formatINR,
  formatLatency,
  shortHash,
} from "../utils/format";

type EngineMode = "reverse" | "forward" | "bridge" | "campaign";

export function InvestigationWorkspacePage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { hotBranches, unmaskedByUtr, switchMode, notify, tourStep } =
    useWorkbench();

  const [cases, setCases] = useState<WorkbenchCase[]>([]);
  const [activeCaseId, setActiveCaseId] = useState<string>(
    searchParams.get("case") ?? "CASE-2041"
  );
  const [engineMode, setEngineMode] = useState<EngineMode>("reverse");

  // Trace states
  const [loadingTrace, setLoadingTrace] = useState(false);
  const [reverseTrace, setReverseTrace] = useState<TraceResponse | null>(null);
  const [forwardTrace, setForwardTrace] = useState<ForwardTraceResponse | null>(
    null
  );
  const [bridgeTrace, setBridgeTrace] = useState<BridgeTraceResponse | null>(
    null
  );
  const [campaignTrace, setCampaignTrace] = useState<CampaignResponse | null>(
    null
  );

  const [activePathIndex, setActivePathIndex] = useState(0);
  const [selectedUtr, setSelectedUtr] = useState<string | null>(null);
  const [pivotedSibling, setPivotedSibling] = useState<HiddenSibling | null>(
    null
  );

  // Load cases list once
  useEffect(() => {
    api
      .listCases()
      .then((res) => {
        setCases(res.cases);
        const paramCase = searchParams.get("case");
        if (paramCase && res.cases.some((c) => c.case_id === paramCase)) {
          setActiveCaseId(paramCase);
        } else if (res.cases.length > 0 && !res.cases.some((c) => c.case_id === activeCaseId)) {
          setActiveCaseId(res.cases[0].case_id);
        }
      })
      .catch((err) => {
        notify(
          err instanceof Error ? err.message : "Failed to load scenario queue",
          "error"
        );
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [switchMode]);

  const activeCase = useMemo(
    () => cases.find((c) => c.case_id === activeCaseId) ?? cases[0] ?? null,
    [cases, activeCaseId]
  );

  const runReverseTrace = useCallback(
    async (c: WorkbenchCase) => {
      setLoadingTrace(true);
      setPivotedSibling(null);
      setActivePathIndex(0);
      setSelectedUtr(null);
      try {
        const res = await api.traceReverse({
          suspect_hash: c.suspect_hash,
          anchor_time_ms: c.anchor_time_ms,
          anchor_amount_paise: c.anchor_amount_paise,
          max_depth: 5,
        });
        setReverseTrace(res);
      } catch (err) {
        notify(
          err instanceof Error ? err.message : "Reverse trace failed",
          "error"
        );
      } finally {
        setLoadingTrace(false);
      }
    },
    [notify]
  );

  // Automatically trace when activeCase changes or switchMode reseeds
  useEffect(() => {
    if (!activeCase) return;
    setEngineMode("reverse");
    void runReverseTrace(activeCase);
  }, [activeCase, switchMode, runReverseTrace]);

  async function handleEngineModeSwitch(mode: EngineMode) {
    if (!activeCase) return;
    setEngineMode(mode);
    setActivePathIndex(0);
    setSelectedUtr(null);

    if (mode === "reverse") {
      await runReverseTrace(activeCase);
      return;
    }

    setLoadingTrace(true);
    try {
      const originEdge = reverseTrace?.paths[0]?.edges[0];
      const sourceHash = originEdge?.from_hash ?? activeCase.suspect_hash;
      const sourceTime = originEdge?.timestamp_ms ?? activeCase.anchor_time_ms - 20 * 60_000;
      const sourceAmt = originEdge?.amount_paise ?? activeCase.anchor_amount_paise;

      if (mode === "forward") {
        const res = await api.traceForward({
          source_hash: sourceHash,
          anchor_time_ms: sourceTime,
          anchor_amount_paise: sourceAmt,
          max_depth: 5,
        });
        setForwardTrace(res);
      } else if (mode === "bridge") {
        const res = await api.traceBridge({
          source_hash: sourceHash,
          target_hash: activeCase.suspect_hash,
          start_time_ms: Math.max(0, sourceTime - 5 * 60_000),
          end_time_ms: activeCase.anchor_time_ms + 5 * 60_000,
          amount_paise: activeCase.anchor_amount_paise,
          max_depth: 6,
        });
        setBridgeTrace(res);
      } else if (mode === "campaign") {
        const highRiskAnchors = cases
          .filter((c) => c.risk === "CRITICAL" || c.risk === "HIGH")
          .slice(0, 3)
          .map((c) => ({
            suspect_hash: c.suspect_hash,
            anchor_time_ms: c.anchor_time_ms,
            anchor_amount_paise: c.anchor_amount_paise,
            max_depth: 5,
          }));
        const res = await api.investigateCampaign({
          anchors:
            highRiskAnchors.length > 0
              ? highRiskAnchors
              : [
                  {
                    suspect_hash: activeCase.suspect_hash,
                    anchor_time_ms: activeCase.anchor_time_ms,
                    anchor_amount_paise: activeCase.anchor_amount_paise,
                    max_depth: 5,
                  },
                ],
          min_shared_suspects: 1,
        });
        setCampaignTrace(res);
      }
    } catch (err) {
      notify(
        err instanceof Error ? err.message : `Failed to run ${mode} trace`,
        "error"
      );
    } finally {
      setLoadingTrace(false);
    }
  }

  async function handlePivotSibling(sibling: HiddenSibling) {
    setLoadingTrace(true);
    setPivotedSibling(sibling);
    setEngineMode("reverse");
    try {
      const res = await api.traceReverse({
        suspect_hash: sibling.sibling_hash,
        anchor_time_ms: sibling.timestamp_ms,
        anchor_amount_paise: sibling.amount_paise,
        max_depth: 5,
      });
      setReverseTrace(res);
      setActivePathIndex(0);
      setSelectedUtr(sibling.utr_id);
      notify(`Pivoted lineage trace onto accomplice ${sibling.utr_id}`, "info");
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Sibling pivot trace failed",
        "error"
      );
    } finally {
      setLoadingTrace(false);
    }
  }

  // Normalize active display paths & metrics across all 4 engine modes
  const displayState = useMemo(() => {
    if (engineMode === "forward" && forwardTrace) {
      return {
        paths: forwardTrace.paths,
        siblings: [] as HiddenSibling[],
        supernodes: forwardTrace.stopped_supernodes,
        cycles: forwardTrace.cycles_detected,
        suspectHash:
          forwardTrace.paths[0]?.edges[forwardTrace.paths[0].edges.length - 1]
            ?.to_hash ?? forwardTrace.source_hash,
        confidence: forwardTrace.paths[0]?.confidence ?? 0,
        attributedPaise:
          forwardTrace.flow_summary?.total_attributed_paise ??
          forwardTrace.anchor_amount_paise,
        velocityPaisePerMin: 0,
        elapsedMs: forwardTrace.metrics.elapsed_ms,
        subtitle: "Forward Contagion",
      };
    }

    if (engineMode === "bridge" && bridgeTrace) {
      return {
        paths: bridgeTrace.bridge_paths,
        siblings: [] as HiddenSibling[],
        supernodes: bridgeTrace.stopped_supernodes,
        cycles: [],
        suspectHash: bridgeTrace.target_hash,
        confidence: bridgeTrace.bridge_paths[0]?.confidence ?? 0,
        attributedPaise: bridgeTrace.amount_paise,
        velocityPaisePerMin: 0,
        elapsedMs: bridgeTrace.metrics.elapsed_ms,
        subtitle: `Meet-in-the-Middle Bridge (${bridgeTrace.meeting_nodes.length} meeting nodes)`,
      };
    }

    if (engineMode === "campaign" && campaignTrace) {
      const syntheticPath: ScoredPath | null =
        campaignTrace.unified_edges.length > 0
          ? {
              path_id: "campaign-unified",
              confidence:
                campaignTrace.shared_origins[0]?.mean_confidence ?? 0.88,
              flags: ["CAMPAIGN_FUSION"],
              edges: campaignTrace.unified_edges.slice(0, 12).map((e) => ({
                utr_id: e.utr_id,
                from_hash: e.from_hash,
                to_hash: e.to_hash,
                amount_paise: e.amount_paise,
                timestamp_ms: e.timestamp_ms,
                channel: e.channel,
                origin_bank_id: e.origin_bank_id,
                provenance_locked: e.provenance_locked,
                has_provenance_blob: e.has_provenance_blob,
                hop_score: e.max_hop_score,
                score_breakdown: { time: 0, amount: 0, cold_edge: 0 },
              })),
            }
          : null;
      return {
        paths: syntheticPath ? [syntheticPath] : [],
        siblings: [] as HiddenSibling[],
        supernodes: campaignTrace.stopped_supernodes,
        cycles: [],
        suspectHash: campaignTrace.suspect_hashes[0] ?? "",
        confidence: syntheticPath?.confidence ?? 0,
        attributedPaise: campaignTrace.shared_origins.reduce(
          (acc, o) => acc + o.combined_attributed_paise,
          0
        ),
        velocityPaisePerMin: 0,
        elapsedMs: campaignTrace.campaign_metrics.total_elapsed_ms,
        subtitle: `Campaign Fusion (${campaignTrace.campaign_metrics.suspects_investigated} suspects · ${campaignTrace.campaign_metrics.total_unique_edges} edges)`,
      };
    }

    const topPath = reverseTrace?.paths[activePathIndex] ?? reverseTrace?.paths[0];
    return {
      paths: reverseTrace?.paths ?? [],
      siblings: reverseTrace?.hidden_siblings ?? [],
      supernodes: reverseTrace?.stopped_supernodes ?? [],
      cycles: reverseTrace?.cycles_detected ?? [],
      suspectHash:
        reverseTrace?.suspect_hash ?? activeCase?.suspect_hash ?? "",
      confidence: topPath?.confidence ?? 0,
      attributedPaise:
        reverseTrace?.flow_summary?.total_attributed_paise ??
        activeCase?.anchor_amount_paise ??
        0,
      velocityPaisePerMin:
        topPath?.path_velocity?.velocity_paise_per_min ?? 0,
      elapsedMs: reverseTrace?.metrics.elapsed_ms ?? 0,
      subtitle: pivotedSibling
        ? `Pivoted Accomplice ${pivotedSibling.utr_id}`
        : activeCase?.title ?? "Investigation",
    };
  }, [
    engineMode,
    forwardTrace,
    bridgeTrace,
    campaignTrace,
    reverseTrace,
    activePathIndex,
    activeCase,
    pivotedSibling,
  ]);

  const activePath = displayState.paths[activePathIndex] ?? displayState.paths[0];
  const ledgerEdges: ScoredEdge[] = activePath?.edges ?? [];
  const allPathUtrs = useMemo(() => {
    const utrs = ledgerEdges.map((e) => e.utr_id);
    for (const s of displayState.siblings) {
      if (!utrs.includes(s.utr_id)) utrs.push(s.utr_id);
    }
    return utrs;
  }, [ledgerEdges, displayState.siblings]);

  return (
    <div className="min-h-[calc(100vh-60px)] grid grid-cols-1 xl:grid-cols-[248px_minmax(0,1fr)_316px] bg-[#F8FAFC]">
      {/* LEFT PANEL: SCENARIOS & QUEUE */}
      <aside className="bg-white border-r border-slate-200 p-4 space-y-3">
        <div className="flex items-center justify-between px-1">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
            Scenarios &amp; Queue · {cases.length}
          </span>
        </div>

        <div className="space-y-2.5">
          {cases.map((c) => {
            const isSelected = activeCase?.case_id === c.case_id;
            return (
              <button
                key={c.case_id}
                type="button"
                onClick={() => {
                  if (activeCase?.case_id === c.case_id && pivotedSibling) {
                    setEngineMode("reverse");
                    void runReverseTrace(c);
                  } else {
                    setActiveCaseId(c.case_id);
                    const nextParams = new URLSearchParams(searchParams);
                    nextParams.set("case", c.case_id);
                    setSearchParams(nextParams, { replace: true });
                  }
                }}
                className={`w-full text-left rounded-xl border p-3 transition-all ${
                  isSelected
                    ? "border-[#5B4FE9] bg-[#F5F6FF] shadow-xs"
                    : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/70"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-semibold text-[#0F172A] truncate">
                    {c.title}
                  </span>
                  <RiskBadge risk={c.risk} />
                </div>
                <div className="mt-1.5 text-[11.5px]">
                  {isSelected ? (
                    <span className="text-slate-600 font-medium">
                      {loadingTrace
                        ? "Tracing…"
                        : `${ledgerEdges.length} hops · ${displayState.paths.length} path${
                            displayState.paths.length === 1 ? "" : "s"
                          }`}
                    </span>
                  ) : (
                    <span className="text-[#5B4FE9] font-medium">
                      Quick trace →
                    </span>
                  )}
                </div>
              </button>
            );
          })}
        </div>

        {/* Phase 2 Engine Mode Selector */}
        <div className="pt-3 border-t border-slate-100">
          <div className="px-1 text-[10.5px] font-bold uppercase tracking-wider text-slate-400 mb-2">
            Graph Engine Mode
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            {(
              [
                ["reverse", "Reverse"],
                ["forward", "Forward"],
                ["bridge", "Bridge"],
                ["campaign", "Campaign"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => void handleEngineModeSwitch(key)}
                className={`rounded-lg border px-2.5 py-1.5 text-[11.5px] font-semibold transition-colors ${
                  engineMode === key
                    ? "border-[#5B4FE9] bg-[#EEF2FF] text-[#4338CA]"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </aside>

      {/* CENTER COLUMN: KPIs + TEMPORAL LINEAGE GRAPH + UTR LEDGER */}
      <section className="p-5 space-y-4 min-w-0">
        {/* 4 KPI Metric Cards */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
          <div className="rounded-xl border border-slate-200 bg-white px-4 py-3.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
            <div className="text-[12px] font-medium text-slate-500">
              Path Confidence
            </div>
            <div className="mt-1 text-[24px] font-bold tracking-tight text-[#0F172A] tabular-nums">
              {(displayState.confidence * 100).toFixed(1)}%
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white px-4 py-3.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
            <div className="text-[12px] font-medium text-slate-500">
              Attributed Flow
            </div>
            <div className="mt-1 text-[24px] font-bold tracking-tight text-[#0F172A] tabular-nums">
              {formatINR(displayState.attributedPaise)}
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white px-4 py-3.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
            <div className="text-[12px] font-medium text-slate-500">
              Relay Velocity
            </div>
            <div className="mt-1 text-[22px] font-bold tracking-tight text-[#0F172A] tabular-nums">
              {displayState.velocityPaisePerMin > 0 ? (
                <>
                  {formatINR(displayState.velocityPaisePerMin)}
                  <span className="text-[12px] font-medium text-slate-400 ml-0.5">
                    /min
                  </span>
                </>
              ) : (
                <span className="text-slate-400 text-[18px]">—</span>
              )}
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white px-4 py-3.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
            <div className="text-[12px] font-medium text-slate-500">
              Trace Latency
            </div>
            <div className="mt-1 text-[24px] font-bold tracking-tight text-[#0F172A] tabular-nums">
              {formatLatency(displayState.elapsedMs)}
            </div>
          </div>
        </div>

        {/* Interactive Temporal Fund Lineage Graph */}
        <LineageGraph
          title={`Temporal Fund Lineage · ${displayState.subtitle}`}
          paths={displayState.paths}
          activePathIndex={activePathIndex}
          hiddenSiblings={displayState.siblings}
          stoppedSupernodes={displayState.supernodes}
          cyclesDetected={displayState.cycles}
          suspectHash={displayState.suspectHash}
          unmaskedByUtr={unmaskedByUtr}
          selectedUtr={selectedUtr}
          onSelectUtr={(utr) => setSelectedUtr(utr)}
          showAllPaths={activeCase?.scenario_key === "split_recombine"}
        />

        {/* Path Selector + Flags Strip when multiple paths exist */}
        {displayState.paths.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 px-1">
            <div className="flex flex-wrap items-center gap-1.5">
              {displayState.paths.slice(0, 6).map((p, idx) => (
                <button
                  key={p.path_id}
                  type="button"
                  onClick={() => setActivePathIndex(idx)}
                  className={`rounded-md px-2.5 py-1 text-[11.5px] font-semibold transition-colors ${
                    activePathIndex === idx
                      ? "bg-[#5B4FE9] text-white"
                      : "bg-white border border-slate-200 text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Path #{idx + 1} · {(p.confidence * 100).toFixed(0)}%
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {(activePath?.flags ?? []).map((flag) => (
                <span
                  key={flag}
                  className="rounded-md bg-slate-100 border border-slate-200 px-2 py-0.5 text-[10.5px] font-semibold text-slate-600 font-mono-tabular"
                >
                  {flag}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Hop-by-Hop UTR Ledger Table */}
        <div className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="py-2.5 px-4">Hop</th>
                  <th className="py-2.5 px-3">UTR</th>
                  <th className="py-2.5 px-3">From → To</th>
                  <th className="py-2.5 px-3 text-right">Amount</th>
                  <th className="py-2.5 px-3">Time</th>
                  <th className="py-2.5 px-4 text-right" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-[13px]">
                {ledgerEdges.length === 0 ? (
                  <tr>
                    <td
                      colSpan={6}
                      className="py-8 text-center text-slate-400 text-xs"
                    >
                      {loadingTrace
                        ? "Executing temporal beam search…"
                        : "No hops available for this trace."}
                    </td>
                  </tr>
                ) : (
                  ledgerEdges.map((edge, idx) => {
                    const unmasked = unmaskedByUtr[edge.utr_id];
                    const isSelected = selectedUtr === edge.utr_id;
                    const fromLabel =
                      unmasked?.status === "UNMASKED" &&
                      unmasked.decrypted_provenance
                        ? unmasked.decrypted_provenance.home_branch_code
                        : `${edge.origin_bank_id} ···${edge.from_hash.slice(-4)}`;
                    const toLabel =
                      edge.to_hash === displayState.suspectHash
                        ? "Suspect"
                        : `···${edge.to_hash.slice(-4)}`;

                    return (
                      <tr
                        key={edge.utr_id}
                        onClick={() => setSelectedUtr(edge.utr_id)}
                        className={`cursor-pointer transition-colors ${
                          isSelected
                            ? "bg-[#F5F6FF]"
                            : "hover:bg-slate-50/80"
                        }`}
                      >
                        <td className="py-3 px-4 font-medium text-slate-500 font-mono-tabular">
                          {idx + 1}
                        </td>
                        <td className="py-3 px-3 font-semibold text-[#0F172A] font-mono-tabular whitespace-nowrap">
                          {edge.utr_id}
                        </td>
                        <td className="py-3 px-3 text-slate-700 whitespace-nowrap">
                          <span className="font-medium">{fromLabel}</span>
                          <span className="mx-1.5 text-slate-400">→</span>
                          <span className="font-mono-tabular">{toLabel}</span>
                        </td>
                        <td className="py-3 px-3 text-right font-semibold text-[#0F172A] font-mono-tabular whitespace-nowrap">
                          {formatINR(edge.amount_paise)}
                        </td>
                        <td className="py-3 px-3 text-slate-600 font-mono-tabular whitespace-nowrap">
                          {formatClockTime(edge.timestamp_ms)}
                        </td>
                        <td className="py-3 px-4 text-right whitespace-nowrap">
                          {unmasked?.status === "UNMASKED" ? (
                            <span className="inline-flex items-center rounded-md bg-[#DCFCE7] px-2.5 py-1 text-[11.5px] font-semibold text-[#15803D]">
                              Unmasked ✓
                            </span>
                          ) : unmasked?.status === "STRIPPED_BY_LEGACY_HUB" ? (
                            <span className="inline-flex items-center rounded-md bg-[#FEF3C7] px-2.5 py-1 text-[11.5px] font-semibold text-[#B45309]">
                              Legacy Stripped
                            </span>
                          ) : (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelectedUtr(edge.utr_id);
                              }}
                              className="rounded-lg border border-[#C7D2FE] bg-white hover:bg-[#EEF2FF] px-3 py-1 text-[12px] font-semibold text-[#4F46E5] transition-colors"
                            >
                              Unmask UTR
                            </button>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {/* RIGHT COLUMN: INTELLIGENCE & GOVERNANCE */}
      <aside className="bg-white border-l border-slate-200 p-4 space-y-4">
        <div className="px-1 text-[11px] font-bold uppercase tracking-wider text-slate-500">
          Intelligence &amp; Governance
        </div>

        <HotBranchCard branches={hotBranches} />

        <div
          className={
            tourStep === 1
              ? "rounded-xl ring-2 ring-[#5B4FE9] ring-offset-2 transition-shadow"
              : ""
          }
        >
          <SiblingAccomplicesCard
            siblings={displayState.siblings}
            pivotedSibling={pivotedSibling}
            onPivotTrace={(s) => void handlePivotSibling(s)}
            onClearPivot={() => {
              if (activeCase) void runReverseTrace(activeCase);
            }}
          />
        </div>

        <div
          className={
            tourStep === 3
              ? "rounded-xl ring-2 ring-[#5B4FE9] ring-offset-2 transition-shadow"
              : ""
          }
        >
          <BreakGlassPanel
            caseId={activeCase?.case_id ?? "CASE-2041"}
            caseTitle={activeCase?.title ?? "Mule Ring BR042"}
            selectedUtr={selectedUtr}
            allPathUtrs={allPathUtrs}
            onUnmasked={() => {
              // Graph & HotBranchCard react automatically via WorkbenchContext
            }}
          />
        </div>

        {/* Quick Hash Reference Footer */}
        {activeCase && (
          <div className="px-1 pt-1 text-[11px] text-slate-400 font-mono-tabular">
            Anchor hash: {shortHash(activeCase.suspect_hash, 8, 6)}
          </div>
        )}
      </aside>
    </div>
  );
}
