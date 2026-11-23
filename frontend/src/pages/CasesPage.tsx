import { useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { ScenariosMap, WorkbenchCase } from "../types/api";
import { RiskBadge } from "../components/ui/Badges";
import { formatINR, formatSLA } from "../utils/format";
import { useWorkbench } from "../context/WorkbenchContext";
import { NewCaseModal } from "../components/cases/NewCaseModal";

export function CasesPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { officerId, notify } = useWorkbench();

  const [cases, setCases] = useState<WorkbenchCase[]>([]);
  const [scenarios, setScenarios] = useState<ScenariosMap>({});
  const [loading, setLoading] = useState(true);

  const [search, setSearch] = useState("");
  const [riskFilter, setRiskFilter] = useState("All");
  const [typologyFilter, setTypologyFilter] = useState(
    searchParams.get("typology") ?? "All"
  );
  const [ownerFilter, setOwnerFilter] = useState<"All" | "Me" | "Unassigned">(
    "All"
  );
  const [modalOpen, setModalOpen] = useState(false);

  const loadCases = useCallback(async () => {
    setLoading(true);
    try {
      const ownerParam =
        ownerFilter === "Me"
          ? officerId
          : ownerFilter === "Unassigned"
          ? "Unassigned"
          : undefined;
      const [caseRes, scMap] = await Promise.all([
        api.listCases({
          search: search.trim() || undefined,
          risk: riskFilter !== "All" ? riskFilter : undefined,
          typology: typologyFilter !== "All" ? typologyFilter : undefined,
          owner: ownerParam,
        }),
        api.getScenarios(),
      ]);
      setCases(caseRes.cases);
      setScenarios(scMap);
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to load cases",
        "error"
      );
    } finally {
      setLoading(false);
    }
  }, [officerId, ownerFilter, riskFilter, search, typologyFilter, notify]);

  useEffect(() => {
    void loadCases();
  }, [loadCases]);

  async function handleAssign(c: WorkbenchCase) {
    try {
      const updated = await api.updateCase(c.case_id, {
        owner: officerId,
        status: "Tracing",
      });
      setCases((prev) =>
        prev.map((item) => (item.case_id === updated.case_id ? updated : item))
      );
      notify(`Assigned ${updated.case_id} to ${officerId}`, "success");
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to assign case",
        "error"
      );
    }
  }

  return (
    <div className="p-7 space-y-5 max-w-[1440px]">
      {/* Search & Filter Toolbar */}
      <div className="rounded-xl border border-slate-200 bg-white p-3 flex flex-wrap items-center gap-2.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <input
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search case ID, UTR, account, branch"
          className="flex-1 min-w-[240px] rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-[13.5px] text-slate-800 placeholder:text-slate-400 focus:border-[#5B4FE9] focus:outline-none"
        />

        <select
          aria-label="Filter by risk"
          value={riskFilter}
          onChange={(e) => setRiskFilter(e.target.value)}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] font-medium text-slate-700 hover:bg-slate-50 focus:border-[#5B4FE9] focus:outline-none"
        >
          <option value="All">Risk: All</option>
          <option value="CRITICAL">Risk: Critical</option>
          <option value="HIGH">Risk: High</option>
          <option value="MEDIUM">Risk: Medium</option>
          <option value="LOW">Risk: Low</option>
        </select>

        <select
          aria-label="Filter by typology"
          value={typologyFilter}
          onChange={(e) => {
            setTypologyFilter(e.target.value);
            if (e.target.value === "All") {
              searchParams.delete("typology");
              setSearchParams(searchParams, { replace: true });
            }
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] font-medium text-slate-700 hover:bg-slate-50 focus:border-[#5B4FE9] focus:outline-none"
        >
          <option value="All">Typology: All</option>
          <option value="Mule Ring">Typology: Mule Ring</option>
          <option value="Split & Recombine">Typology: Split &amp; Recombine</option>
          <option value="Round-Trip Cycle">Typology: Round-Trip Cycle</option>
          <option value="Supernode Refund">Typology: Supernode Refund</option>
          <option value="Friend Bill Split">Typology: Friend Bill Split</option>
          <option value="Commingled Salary">Typology: Commingled Salary</option>
        </select>

        <select
          aria-label="Filter by owner"
          value={ownerFilter}
          onChange={(e) =>
            setOwnerFilter(e.target.value as "All" | "Me" | "Unassigned")
          }
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] font-medium text-slate-700 hover:bg-slate-50 focus:border-[#5B4FE9] focus:outline-none"
        >
          <option value="All">Owner: All</option>
          <option value="Me">Owner: Me</option>
          <option value="Unassigned">Owner: Unassigned</option>
        </select>

        <button
          type="button"
          onClick={() => setModalOpen(true)}
          className="rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] px-4 py-2 text-[13px] font-semibold text-white shadow-xs transition-colors"
        >
          New case
        </button>
      </div>

      {/* Cases Table */}
      <div className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                <th className="py-3 px-5">Case</th>
                <th className="py-3 px-4">Typology</th>
                <th className="py-3 px-4">Risk</th>
                <th className="py-3 px-4 text-right">Exposure</th>
                <th className="py-3 px-4">Owner</th>
                <th className="py-3 px-4">Status</th>
                <th className="py-3 px-4">SLA</th>
                <th className="py-3 px-5 text-right" />
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-[13.5px]">
              {loading && cases.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-10 text-center text-slate-400">
                    Loading AML cases…
                  </td>
                </tr>
              ) : cases.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-10 text-center text-slate-500">
                    No cases match the current filters.
                  </td>
                </tr>
              ) : (
                cases.map((c) => {
                  const isUnassigned = c.owner.toLowerCase() === "unassigned";
                  const slaUrgent = c.sla_minutes <= 60;
                  return (
                    <tr
                      key={c.case_id}
                      className="hover:bg-slate-50/70 transition-colors"
                    >
                      <td className="py-3.5 px-5 font-bold text-[#0F172A] font-mono-tabular whitespace-nowrap">
                        {c.case_id}
                      </td>
                      <td className="py-3.5 px-4 text-slate-800 font-medium">
                        {c.title}
                      </td>
                      <td className="py-3.5 px-4">
                        <RiskBadge risk={c.risk} />
                      </td>
                      <td className="py-3.5 px-4 text-right font-semibold text-[#0F172A] font-mono-tabular whitespace-nowrap">
                        {formatINR(c.exposure_paise)}
                      </td>
                      <td className="py-3.5 px-4 text-slate-700 font-mono-tabular text-[13px]">
                        {c.owner}
                      </td>
                      <td className="py-3.5 px-4 text-slate-600">{c.status}</td>
                      <td
                        className={`py-3.5 px-4 font-mono-tabular text-[13px] whitespace-nowrap ${
                          slaUrgent
                            ? "font-bold text-[#B45309]"
                            : "text-slate-600"
                        }`}
                      >
                        {formatSLA(c.sla_minutes)}
                      </td>
                      <td className="py-3.5 px-5 text-right">
                        {isUnassigned ? (
                          <button
                            type="button"
                            onClick={() => void handleAssign(c)}
                            className="rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3.5 py-1.5 text-[12.5px] font-medium text-slate-700 transition-colors"
                          >
                            Assign
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() =>
                              navigate(
                                `/investigation?case=${encodeURIComponent(
                                  c.case_id
                                )}`
                              )
                            }
                            className="rounded-lg border border-slate-200 bg-white hover:border-[#5B4FE9] hover:text-[#5B4FE9] px-3.5 py-1.5 text-[12.5px] font-medium text-slate-700 transition-colors"
                          >
                            Open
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

      {modalOpen && (
        <NewCaseModal
          scenarios={scenarios}
          onClose={() => setModalOpen(false)}
          onCaseCreated={(created) => setCases((prev) => [created, ...prev])}
        />
      )}
    </div>
  );
}
