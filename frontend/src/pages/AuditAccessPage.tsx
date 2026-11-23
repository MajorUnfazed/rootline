import React, { useCallback, useEffect, useState } from "react";
import { Check, AlertTriangle, RefreshCw, Download, Printer } from "lucide-react";
import { api } from "../api/client";
import type { AuditLogEntry, AuditVerifyResponse } from "../types/api";
import { useWorkbench } from "../context/WorkbenchContext";
import { formatClockTime, shortHash } from "../utils/format";

const ROLES_MATRIX = [
  { role: "Analyst", trace: "✓", unmask: "Request", audit: "—" },
  { role: "Keyholder", trace: "✓", unmask: "Approve", audit: "—" },
  { role: "Auditor", trace: "—", unmask: "—", audit: "✓" },
  { role: "Admin", trace: "—", unmask: "—", audit: "Config" },
];

export function AuditAccessPage() {
  const { hotBranches, refreshSystem, notify } = useWorkbench();

  const [entries, setEntries] = useState<AuditLogEntry[]>([]);
  const [verify, setVerify] = useState<AuditVerifyResponse | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [caseFilter, setCaseFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [verifying, setVerifying] = useState(false);

  const loadAudit = useCallback(async () => {
    setLoading(true);
    try {
      const [logsRes, verifyRes] = await Promise.all([
        api.getAuditLogs(100, caseFilter.trim() || undefined),
        api.verifyAuditChain(),
      ]);
      setEntries(logsRes.entries);
      setVerify(verifyRes);
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to load audit log",
        "error"
      );
    } finally {
      setLoading(false);
    }
  }, [caseFilter, notify]);

  useEffect(() => {
    void loadAudit();
  }, [loadAudit]);

  async function handleVerifyChain() {
    setVerifying(true);
    try {
      const res = await api.verifyAuditChain();
      setVerify(res);
      await refreshSystem();
      notify(
        res.chain_valid
          ? `SHA-256 chain verified intact (${res.total_records} records)`
          : `Chain integrity failure at record #${res.tampered_record_id}`,
        res.chain_valid ? "success" : "error"
      );
    } finally {
      setVerifying(false);
    }
  }

  async function handleExportSTR() {
    try {
      const [casesRes, verifyRes, logsRes] = await Promise.all([
        api.listCases(),
        api.verifyAuditChain(),
        api.getAuditLogs(200),
      ]);
      const report = {
        schema: "FIU-IND-STR-EXPORT-V1",
        generated_at_iso: new Date().toISOString(),
        tenant: "BANK_A",
        consortium: ["BANK_A", "BANK_B", "BANK_C"],
        data_residency: "India, on-prem",
        audit_chain_verification: verifyRes,
        hot_bank_branches: hotBranches,
        cases: casesRes.cases,
        audit_ledger: logsRes.entries,
      };
      const blob = new Blob([JSON.stringify(report, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `headwater-fiu-ind-str-${new Date()
        .toISOString()
        .slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      notify("Exported FIU-IND STR compliance bundle (JSON)", "success");
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to export STR",
        "error"
      );
    }
  }

  function handleAuditPdf() {
    window.print();
  }

  const chainValid = verify ? verify.chain_valid : true;

  return (
    <div className="p-7 space-y-5 max-w-[1440px]">
      {/* Top Card: SHA-256 Hash-Chained Audit Ledger */}
      <section className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="px-5 py-3.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3 no-print">
          <div className="flex items-center gap-3">
            <span className="text-[13.5px] font-semibold text-[#0F172A]">
              Append-only SHA-256 Audit Chain
            </span>
            {verify && (
              <span className="text-[11.5px] text-slate-500 font-mono-tabular">
                {verify.total_records} record
                {verify.total_records === 1 ? "" : "s"} · head{" "}
                {shortHash(verify.latest_hash, 6, 6)}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={caseFilter}
              onChange={(e) => setCaseFilter(e.target.value)}
              placeholder="Filter by Case ID…"
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-mono-tabular focus:border-[#5B4FE9] focus:outline-none"
            />
            <button
              type="button"
              disabled={verifying}
              onClick={() => void handleVerifyChain()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${verifying ? "animate-spin" : ""}`}
              />
              Verify Chain
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                <th className="py-3 px-5">#</th>
                <th className="py-3 px-4">Time</th>
                <th className="py-3 px-4">Actor</th>
                <th className="py-3 px-4">Action</th>
                <th className="py-3 px-4">Hash</th>
                <th className="py-3 px-5 text-center">Chain</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 text-[13.5px]">
              {loading && entries.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    className="py-10 text-center text-slate-400 text-xs"
                  >
                    Loading audit chain…
                  </td>
                </tr>
              ) : entries.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    className="py-10 text-center text-slate-500 text-xs"
                  >
                    Audit ledger is clean (0 records). Execute a Break-Glass
                    disclosure, approval signature, or switch mode toggle to
                    record immutable SHA-256 entries.
                  </td>
                </tr>
              ) : (
                entries.map((entry) => {
                  const isExpanded = expandedId === entry.id;
                  const isTamperedRow =
                    verify &&
                    !verify.chain_valid &&
                    verify.tampered_record_id === entry.id;

                  return (
                    <React.Fragment key={entry.id}>
                      <tr
                        onClick={() =>
                          setExpandedId(isExpanded ? null : entry.id)
                        }
                        className="cursor-pointer hover:bg-slate-50/70 transition-colors"
                      >
                        <td className="py-3.5 px-5 font-mono-tabular text-slate-600">
                          {entry.id}
                        </td>
                        <td className="py-3.5 px-4 font-mono-tabular text-slate-700 whitespace-nowrap">
                          {formatClockTime(entry.timestamp_ms)}
                        </td>
                        <td className="py-3.5 px-4 font-mono-tabular text-[#0F172A] font-medium whitespace-nowrap">
                          {entry.actor_id}
                        </td>
                        <td className="py-3.5 px-4 text-slate-700">
                          <span className="font-medium">{entry.action}</span>
                          <span className="ml-2 text-xs text-slate-500 font-mono-tabular">
                            {entry.target_id}
                          </span>
                        </td>
                        <td className="py-3.5 px-4 font-mono-tabular text-slate-600 text-[12.5px] whitespace-nowrap">
                          {shortHash(entry.entry_hash, 4, 4)}
                        </td>
                        <td className="py-3.5 px-5 text-center">
                          {chainValid && !isTamperedRow ? (
                            <span className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-[#DCFCE7] text-[#15803D]">
                              <Check className="h-3.5 w-3.5 stroke-[2.5]" />
                            </span>
                          ) : (
                            <span className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-[#FEE2E2] text-[#DC2626]">
                              <AlertTriangle className="h-3.5 w-3.5" />
                            </span>
                          )}
                        </td>
                      </tr>
                      {isExpanded && (
                        <tr className="bg-[#F8FAFC]">
                          <td colSpan={6} className="px-6 py-3 text-xs space-y-1">
                            <div className="text-slate-700">
                              <strong className="text-slate-500 uppercase text-[10.5px] mr-2">
                                Case:
                              </strong>
                              <span className="font-mono-tabular">
                                {entry.case_id}
                              </span>
                              <strong className="text-slate-500 uppercase text-[10.5px] ml-4 mr-2">
                                Reason:
                              </strong>
                              <span>{entry.reason || "—"}</span>
                            </div>
                            <div className="font-mono-tabular text-[11px] text-slate-500 break-all">
                              prev_hash: {entry.prev_hash}
                            </div>
                            <div className="font-mono-tabular text-[11px] text-slate-700 break-all">
                              entry_hash: {entry.entry_hash}
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Bottom 2 Cards: Roles & Permissions + Deployment & Reporting */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        {/* Roles & permissions */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          <h2 className="text-[14.5px] font-semibold text-[#0F172A] mb-4">
            Roles &amp; permissions
          </h2>
          <div className="overflow-x-auto rounded-lg border border-slate-100">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="py-2.5 px-4">Role</th>
                  <th className="py-2.5 px-4">Trace</th>
                  <th className="py-2.5 px-4">Unmask</th>
                  <th className="py-2.5 px-4">Audit</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-[13.5px]">
                {ROLES_MATRIX.map((r) => (
                  <tr key={r.role}>
                    <td className="py-3 px-4 font-medium text-[#0F172A]">
                      {r.role}
                    </td>
                    <td className="py-3 px-4 text-slate-700">{r.trace}</td>
                    <td className="py-3 px-4 text-slate-700">{r.unmask}</td>
                    <td className="py-3 px-4 text-slate-700">{r.audit}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Deployment & reporting */}
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.03)] flex flex-col justify-between">
          <div>
            <h2 className="text-[14.5px] font-semibold text-[#0F172A] mb-3">
              Deployment &amp; reporting
            </h2>
            <dl className="divide-y divide-slate-100 text-[13.5px]">
              <div className="py-3 flex items-center justify-between">
                <dt className="text-slate-600">SSO</dt>
                <dd className="font-semibold text-[#0F172A]">
                  SAML 2.0 / Okta
                </dd>
              </div>
              <div className="py-3 flex items-center justify-between">
                <dt className="text-slate-600">Data residency</dt>
                <dd className="font-semibold text-[#0F172A]">India, on-prem</dd>
              </div>
              <div className="py-3 flex items-center justify-between">
                <dt className="text-slate-600">SIEM export</dt>
                <dd className="font-semibold text-[#0F172A]">Splunk, syslog</dd>
              </div>
            </dl>
          </div>

          <div className="mt-5 flex flex-wrap items-center gap-2.5 no-print">
            <button
              type="button"
              onClick={() => void handleExportSTR()}
              className="inline-flex items-center gap-2 rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] px-4 py-2.5 text-[13px] font-semibold text-white shadow-xs transition-colors"
            >
              <Download className="h-4 w-4" />
              Export STR (FIU-IND)
            </button>
            <button
              type="button"
              onClick={handleAuditPdf}
              className="inline-flex items-center gap-2 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 px-4 py-2.5 text-[13px] font-semibold text-slate-700 transition-colors"
            >
              <Printer className="h-4 w-4" />
              Audit PDF
            </button>
          </div>
        </section>
      </div>
    </div>
  );
}
