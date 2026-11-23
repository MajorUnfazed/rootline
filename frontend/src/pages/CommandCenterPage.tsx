import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { WorkbenchOverview } from "../types/api";
import { TonePill } from "../components/ui/Badges";
import { formatLatency } from "../utils/format";

export function CommandCenterPage() {
  const navigate = useNavigate();
  const [overview, setOverview] = useState<WorkbenchOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .getOverview()
      .then((data) => {
        if (active) {
          setOverview(data);
          setError(null);
        }
      })
      .catch((err) => {
        if (active) {
          setError(err instanceof Error ? err.message : "Failed to load overview");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading && !overview) {
    return (
      <div className="p-7 space-y-5 max-w-[1440px]">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {[0, 1, 2, 3].map((i) => (
            <div
              key={i}
              className="h-24 rounded-xl border border-slate-200 bg-white p-5 animate-pulse"
            />
          ))}
        </div>
      </div>
    );
  }

  if (error || !overview) {
    return (
      <div className="p-7 max-w-[1440px]">
        <div className="rounded-xl border border-red-200 bg-red-50 p-5 text-sm text-red-700">
          {error ?? "Unable to load Command Center metrics."}
        </div>
      </div>
    );
  }

  const { kpis, typology_breakdown, attention_items, consortium_nodes } =
    overview;

  return (
    <div className="p-7 space-y-5 max-w-[1440px]">
      {/* Top 4 KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-xl border border-slate-200 bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <div className="text-[12.5px] font-medium text-slate-500">
            Open cases
          </div>
          <div className="mt-1.5 text-[28px] font-bold tracking-tight text-[#0F172A] tabular-nums">
            {kpis.open_cases}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <div className="text-[12.5px] font-medium text-slate-500">
            Critical / High
          </div>
          <div className="mt-1.5 text-[28px] font-bold tracking-tight text-[#DC2626] tabular-nums">
            {kpis.critical_high}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <div className="text-[12.5px] font-medium text-slate-500">
            Median time to trace
          </div>
          <div className="mt-1.5 text-[28px] font-bold tracking-tight text-[#0F172A] tabular-nums">
            {formatLatency(kpis.median_trace_ms)}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <div className="text-[12.5px] font-medium text-slate-500">
            SLA urgent (&lt;1h)
          </div>
          <div className="mt-1.5 text-[28px] font-bold tracking-tight text-[#0F172A] tabular-nums">
            {kpis.sla_urgent_count}
          </div>
        </div>
      </div>

      {/* Middle 2 Cards */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        {/* Open cases by typology */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <h2 className="text-[14.5px] font-semibold text-[#0F172A]">
            Open cases by typology
          </h2>
          <div className="mt-5 space-y-4">
            {typology_breakdown.map((row) => {
              const widthPct = Math.max(row.count > 0 ? 12 : 0, Math.round(row.ratio * 84));
              return (
                <button
                  key={row.typology}
                  type="button"
                  onClick={() =>
                    navigate(
                      row.typology === "Other"
                        ? "/cases"
                        : `/cases?typology=${encodeURIComponent(row.typology)}`
                    )
                  }
                  className="w-full flex items-center gap-4 group text-left"
                >
                  <span className="w-36 shrink-0 text-[13.5px] text-slate-700 group-hover:text-[#5B4FE9] transition-colors">
                    {row.typology}
                  </span>
                  <div className="flex-1 h-2.5 rounded-full bg-slate-100 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-[#5B4FE9] transition-all duration-300"
                      style={{ width: `${widthPct}%` }}
                    />
                  </div>
                  <span className="w-8 text-right text-[13.5px] font-semibold text-[#0F172A] tabular-nums">
                    {row.count}
                  </span>
                </button>
              );
            })}
          </div>
        </section>

        {/* Needs your attention */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <h2 className="text-[14.5px] font-semibold text-[#0F172A]">
            Needs your attention
          </h2>
          <div className="mt-3 divide-y divide-slate-100">
            {attention_items.map((item) => (
              <button
                key={`${item.case_id}-${item.badge}`}
                type="button"
                onClick={() => navigate(item.target_route)}
                className="w-full py-3.5 flex items-center justify-between gap-4 text-left hover:bg-slate-50/80 -mx-2 px-2 rounded-lg transition-colors"
              >
                <div className="min-w-0">
                  <div className="text-[13.5px] text-[#0F172A] truncate">
                    <span className="font-bold font-mono-tabular mr-2">
                      {item.case_id}
                    </span>
                    <span className="font-medium text-slate-700">
                      {item.title}
                    </span>
                  </div>
                  <div className="mt-0.5 text-[12px] text-slate-500 truncate">
                    {item.subtitle}
                  </div>
                </div>
                <div className="shrink-0">
                  <TonePill label={item.badge} tone={item.badge_tone} />
                </div>
              </button>
            ))}
          </div>
        </section>
      </div>

      {/* Bottom Card: Consortium Node Health */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-[14.5px] font-semibold text-[#0F172A]">
            Consortium node health
          </h2>
          <span className="text-[11.5px] font-medium text-slate-400">
            Live SQLite blind-graph telemetry
          </span>
        </div>

        <div className="overflow-x-auto rounded-lg border border-slate-100">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                <th className="py-2.5 px-4">Node</th>
                <th className="py-2.5 px-4">Status</th>
                <th className="py-2.5 px-4">Last Sync</th>
                <th className="py-2.5 px-4">Latency</th>
                <th className="py-2.5 px-4 text-right">Ledger Footprint</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-[13.5px]">
              {consortium_nodes.map((node) => (
                <tr key={node.node} className="hover:bg-slate-50/60">
                  <td className="py-3.5 px-4 font-semibold text-[#0F172A] font-mono-tabular">
                    {node.node}
                  </td>
                  <td className="py-3.5 px-4">
                    <TonePill
                      label={node.status}
                      tone={node.status === "ONLINE" ? "success" : "warning"}
                    />
                  </td>
                  <td className="py-3.5 px-4 text-slate-600">
                    {node.last_sync}
                  </td>
                  <td className="py-3.5 px-4 text-slate-700 font-mono-tabular">
                    {node.latency_ms} ms
                  </td>
                  <td className="py-3.5 px-4 text-right text-slate-500 text-[12.5px] font-mono-tabular">
                    {node.accounts.toLocaleString("en-IN")} accts ·{" "}
                    {node.transactions.toLocaleString("en-IN")} txns
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
