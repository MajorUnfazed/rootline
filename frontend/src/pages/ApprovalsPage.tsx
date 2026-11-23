import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type { BreakGlassRequestItem } from "../types/api";
import { useWorkbench } from "../context/WorkbenchContext";
import { TonePill } from "../components/ui/Badges";
import { formatShortTime, shortHash } from "../utils/format";

const DEFAULT_KEYHOLDERS = [
  "BANK_FRAUD_OFFICER",
  "REGULATOR_RBI",
  "CYBERCRIME_IO",
];

export function ApprovalsPage() {
  const { officerId, notify, refreshSystem, recordUnmaskedResults } =
    useWorkbench();

  const [requests, setRequests] = useState<BreakGlassRequestItem[]>([]);
  const [keyholders, setKeyholders] = useState<string[]>(DEFAULT_KEYHOLDERS);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const loadRequests = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listApprovalRequests();
      setRequests(res.requests);
      if (res.valid_keyholders.length > 0) {
        setKeyholders(res.valid_keyholders);
      }
      setSelectedId((prev) =>
        prev && res.requests.some((r) => r.request_id === prev)
          ? prev
          : res.requests[0]?.request_id ?? null
      );
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to load approval requests",
        "error"
      );
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    void loadRequests();
  }, [loadRequests]);

  const selected = useMemo(
    () => requests.find((r) => r.request_id === selectedId) ?? requests[0] ?? null,
    [requests, selectedId]
  );

  async function handleApprove(requestId: string, approverId: string) {
    setBusyAction(`approve-${approverId}`);
    try {
      const updated = await api.approveRequest(requestId, approverId);
      setRequests((prev) =>
        prev.map((r) => (r.request_id === updated.request_id ? updated : r))
      );
      await refreshSystem();
      notify(
        `${approverId} signed ${requestId} (${updated.approval_count} of 3)`,
        "success"
      );
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Approval failed",
        "error"
      );
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRelease(requestId: string) {
    setBusyAction("release");
    try {
      const res = await api.releaseRequest(requestId, officerId);
      setRequests((prev) =>
        prev.map((r) =>
          r.request_id === res.request.request_id ? res.request : r
        )
      );
      recordUnmaskedResults(res.results);
      await refreshSystem();
      notify(
        `Released decrypted provenance for ${requestId} (${res.results.length} UTRs unmasked)`,
        "success"
      );
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to release provenance",
        "error"
      );
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <div className="p-7 max-w-[1440px]">
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)] gap-5 items-start">
        {/* Left: Requests Table */}
        <section className="rounded-xl border border-slate-200 bg-white overflow-hidden shadow-[0_1px_2px_rgba(15,23,42,0.03)] min-h-[380px]">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-[#F8FAFC] border-b border-slate-200 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="py-3 px-4">Request</th>
                  <th className="py-3 px-3">Case</th>
                  <th className="py-3 px-3">Requested By</th>
                  <th className="py-3 px-4 text-right">Approvals</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-[13.5px]">
                {loading && requests.length === 0 ? (
                  <tr>
                    <td
                      colSpan={4}
                      className="py-12 text-center text-slate-400 text-xs"
                    >
                      Loading break-glass queue…
                    </td>
                  </tr>
                ) : requests.length === 0 ? (
                  <tr>
                    <td
                      colSpan={4}
                      className="py-12 text-center text-slate-500 text-xs"
                    >
                      No break-glass requests yet. Queue one from the
                      Investigation Workspace.
                    </td>
                  </tr>
                ) : (
                  requests.map((req) => {
                    const isSelected = selected?.request_id === req.request_id;
                    return (
                      <tr
                        key={req.request_id}
                        onClick={() => setSelectedId(req.request_id)}
                        className={`cursor-pointer transition-colors ${
                          isSelected
                            ? "bg-[#F1F3FF]"
                            : "hover:bg-slate-50/70"
                        }`}
                      >
                        <td className="py-3.5 px-4 font-bold text-[#0F172A] font-mono-tabular whitespace-nowrap">
                          {req.request_id}
                        </td>
                        <td className="py-3.5 px-3 text-slate-700 font-mono-tabular whitespace-nowrap">
                          {req.case_id}
                        </td>
                        <td className="py-3.5 px-3 text-slate-700 font-mono-tabular text-[13px] whitespace-nowrap">
                          {req.requested_by}
                        </td>
                        <td className="py-3.5 px-4 text-right whitespace-nowrap">
                          {req.status === "RELEASED" ? (
                            <TonePill label="Released" tone="success" />
                          ) : (
                            <TonePill
                              label={`${req.approval_count} of ${req.total_keyholders}`}
                              tone="warning"
                            />
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>

        {/* Right: Selected Request Detail & Keyholder Approvals */}
        <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
          {!selected ? (
            <div className="py-16 text-center text-sm text-slate-400">
              Select a break-glass request to inspect signatures.
            </div>
          ) : (
            <div className="space-y-5">
              <div>
                <h2 className="text-[16px] font-bold text-[#0F172A]">
                  <span className="font-mono-tabular">{selected.request_id}</span>{" "}
                  · {selected.title}
                </h2>

                <div className="mt-3">
                  <div className="text-[11.5px] font-medium text-slate-400">
                    Reason
                  </div>
                  <p className="mt-1 text-[13.5px] text-slate-800 leading-relaxed">
                    {selected.reason}
                  </p>
                </div>

                {/* Target UTR pills */}
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {selected.utr_ids.map((utr) => (
                    <span
                      key={utr}
                      className="rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600 font-mono-tabular"
                    >
                      {utr}
                    </span>
                  ))}
                </div>
              </div>

              {/* 3 Keyholder Rows */}
              <div className="divide-y divide-slate-100 border-t border-b border-slate-100">
                {keyholders.map((kh) => {
                  const token = selected.approvals.find(
                    (a) => a.approver_id === kh
                  );
                  const isApproved = Boolean(token);
                  const isSelf = kh === selected.requested_by;

                  return (
                    <div
                      key={kh}
                      className="py-3.5 flex items-center justify-between gap-4"
                    >
                      <div className="min-w-0">
                        <div className="text-[13.5px] font-bold text-[#0F172A] font-mono-tabular">
                          {kh}
                        </div>
                        <div className="mt-0.5 text-[12px] text-slate-500">
                          {isApproved && token ? (
                            <>
                              Approved{" "}
                              {token.approved_at_ms
                                ? formatShortTime(token.approved_at_ms)
                                : "verified"}{" "}
                              · key ending{" "}
                              <span className="font-mono-tabular">
                                {token.key_fingerprint ??
                                  token.signature.slice(-4).toUpperCase()}
                              </span>
                            </>
                          ) : selected.approval_count >= 2 ? (
                            "Optional third key"
                          ) : (
                            "Awaiting HMAC-SHA256 keyholder approval"
                          )}
                        </div>
                      </div>

                      <div className="shrink-0 flex items-center gap-2">
                        {isApproved ? (
                          <TonePill label="✓ APPROVED" tone="success" />
                        ) : selected.status === "RELEASED" ? (
                          <TonePill label="NOT NEEDED" tone="neutral" />
                        ) : (
                          <>
                            <TonePill label="PENDING" tone="neutral" />
                            <button
                              type="button"
                              disabled={isSelf || busyAction !== null}
                              onClick={() =>
                                void handleApprove(selected.request_id, kh)
                              }
                              className="rounded-lg border border-[#C7D2FE] bg-white hover:bg-[#EEF2FF] px-3 py-1 text-[12px] font-semibold text-[#4F46E5] transition-colors disabled:opacity-40"
                            >
                              {busyAction === `approve-${kh}`
                                ? "Signing…"
                                : "Approve"}
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>

              <p className="text-[12.5px] leading-relaxed text-slate-500">
                {selected.approval_count >= selected.threshold
                  ? "Threshold of 2 of 3 met. The requester cannot approve their own request, and every approval is written to the audit chain."
                  : `Currently ${selected.approval_count} of 3 approvals. At least 2 distinct keyholders must sign before encrypted provenance can be released.`}
              </p>

              {/* Release CTA */}
              {selected.status !== "RELEASED" ? (
                <button
                  type="button"
                  disabled={
                    selected.approval_count < selected.threshold ||
                    busyAction !== null
                  }
                  onClick={() => void handleRelease(selected.request_id)}
                  className="w-full rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] py-3 text-[13.5px] font-semibold text-white shadow-xs transition-colors disabled:opacity-45 disabled:cursor-not-allowed"
                >
                  {busyAction === "release"
                    ? "Decrypting AES-256-GCM Envelopes…"
                    : "Release decrypted provenance"}
                </button>
              ) : (
                <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[11.5px] font-bold uppercase tracking-wider text-emerald-800">
                      Provenance Released &amp; Audited
                    </span>
                    <TonePill label="RELEASED" tone="success" />
                  </div>
                  <div className="space-y-1.5">
                    {(selected.released_results ?? []).map((item) => (
                      <div
                        key={item.utr_id}
                        className="rounded-lg border border-emerald-200/80 bg-white px-3 py-2 text-[12px]"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-bold text-[#0F172A] font-mono-tabular">
                            {item.utr_id}
                          </span>
                          <span className="text-[11px] font-mono-tabular text-slate-400">
                            {item.audit_entry_hash
                              ? `sha256: ${shortHash(item.audit_entry_hash, 6, 6)}`
                              : item.status}
                          </span>
                        </div>
                        {item.decrypted_provenance ? (
                          <div className="mt-1 text-slate-600">
                            <strong className="text-[#0F172A]">
                              {item.decrypted_provenance.home_branch_code}
                            </strong>{" "}
                            ({item.decrypted_provenance.branch_district}) ·
                            Initiated at{" "}
                            {item.decrypted_provenance.initiation_point_id} (
                            {item.decrypted_provenance.initiation_district}) ·
                            Age {item.decrypted_provenance.account_age_days}d
                          </div>
                        ) : (
                          <div className="mt-1 text-amber-800 font-medium">
                            {item.status}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
