import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import type { KeyholderId, UnmaskItemResult } from "../../types/api";
import { useWorkbench } from "../../context/WorkbenchContext";
import { shortHash } from "../../utils/format";

const ALL_KEYHOLDERS: KeyholderId[] = [
  "BANK_FRAUD_OFFICER",
  "REGULATOR_RBI",
  "CYBERCRIME_IO",
];

interface BreakGlassPanelProps {
  caseId: string;
  caseTitle: string;
  selectedUtr: string | null;
  allPathUtrs: string[];
  onUnmasked: (results: UnmaskItemResult[]) => void;
}

export function BreakGlassPanel({
  caseId,
  caseTitle,
  selectedUtr,
  allPathUtrs,
  onUnmasked,
}: BreakGlassPanelProps) {
  const navigate = useNavigate();
  const { officerId, notify, refreshSystem, recordUnmaskedResults } =
    useWorkbench();

  const [selectedKeyholders, setSelectedKeyholders] = useState<KeyholderId[]>([
    "BANK_FRAUD_OFFICER",
    "REGULATOR_RBI",
  ]);
  const [formCaseId, setFormCaseId] = useState(caseId);
  const [reason, setReason] = useState("Suspected mule ring, STR filed");
  const [scope, setScope] = useState<"selected" | "all">("all");
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [lastResults, setLastResults] = useState<UnmaskItemResult[] | null>(
    null
  );

  useEffect(() => {
    setFormCaseId(caseId);
  }, [caseId]);

  useEffect(() => {
    if (selectedUtr) {
      setScope("selected");
    }
  }, [selectedUtr]);

  const targetUtrs =
    scope === "selected" && selectedUtr
      ? [selectedUtr]
      : allPathUtrs.length > 0
      ? allPathUtrs
      : selectedUtr
      ? [selectedUtr]
      : [];

  function toggleKeyholder(kh: KeyholderId) {
    setSelectedKeyholders((prev) =>
      prev.includes(kh) ? prev.filter((item) => item !== kh) : [...prev, kh]
    );
  }

  async function handleExecuteBreakGlass() {
    if (targetUtrs.length === 0) {
      setErrorMsg("Run a trace first so at least one UTR is available.");
      return;
    }
    if (reason.trim().length < 5) {
      setErrorMsg("Reason must be at least 5 characters.");
      return;
    }

    setSubmitting(true);
    setErrorMsg(null);
    try {
      let approvals: Array<{ approver_id: string; signature: string }> = [];
      if (selectedKeyholders.length > 0) {
        const minted = await api.mintApprovals({
          case_id: formCaseId.trim(),
          utr_ids: targetUtrs,
          approver_ids: selectedKeyholders,
        });
        approvals = minted.approvals;
      }

      const res = await api.unmask({
        utr_ids: targetUtrs,
        investigator_id: officerId,
        case_id: formCaseId.trim(),
        reason: reason.trim(),
        approvals,
      });

      setLastResults(res.results);
      recordUnmaskedResults(res.results);
      onUnmasked(res.results);
      await refreshSystem();

      const unmaskedCount = res.results.filter(
        (r) => r.status === "UNMASKED"
      ).length;
      const legacyCount = res.results.filter(
        (r) => r.status === "STRIPPED_BY_LEGACY_HUB"
      ).length;

      if (legacyCount > 0 && unmaskedCount === 0) {
        notify(
          `Legacy hub stripped provenance for ${legacyCount} UTR(s) — logged to SHA-256 chain`,
          "info"
        );
      } else {
        notify(
          `Break-Glass decrypted ${unmaskedCount} UTR(s) with ${res.verified_approvers.length}-of-3 verification`,
          "success"
        );
      }
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Break-Glass verification failed";
      setErrorMsg(msg);
      notify(msg, "error");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSendToQueue() {
    if (targetUtrs.length === 0) {
      setErrorMsg("Select at least one UTR to queue for approvals.");
      return;
    }
    setSubmitting(true);
    setErrorMsg(null);
    try {
      const created = await api.createApprovalRequest({
        case_id: formCaseId.trim(),
        title: caseTitle,
        requested_by: officerId,
        reason: reason.trim(),
        utr_ids: targetUtrs,
      });
      await refreshSystem();
      notify(`Queued ${created.request_id} for multi-party sign-off`, "success");
      navigate("/approvals");
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Failed to queue request";
      setErrorMsg(msg);
      notify(msg, "error");
    } finally {
      setSubmitting(false);
    }
  }

  const primaryResult = lastResults?.[0] ?? null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)] space-y-3">
      <div>
        <div className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
          2-of-3 Break-Glass Provenance Unmask
        </div>
        {/* Keyholder toggle chips */}
        <div className="mt-2 flex flex-wrap gap-1.5">
          {ALL_KEYHOLDERS.map((kh) => {
            const active = selectedKeyholders.includes(kh);
            return (
              <button
                key={kh}
                type="button"
                onClick={() => toggleKeyholder(kh)}
                className={`rounded-md px-2 py-1 text-[10.5px] font-semibold transition-colors ${
                  active
                    ? "bg-[#DCFCE7] text-[#15803D]"
                    : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                }`}
              >
                {kh} {active ? "✓" : ""}
              </button>
            );
          })}
        </div>
      </div>

      {/* Scope indicator */}
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-slate-500 font-medium">Target UTRs</span>
        <div className="flex items-center gap-1">
          {selectedUtr && (
            <button
              type="button"
              onClick={() => setScope("selected")}
              className={`rounded px-2 py-0.5 font-mono-tabular ${
                scope === "selected"
                  ? "bg-[#EEF2FF] text-[#4338CA] font-semibold"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              {selectedUtr}
            </button>
          )}
          <button
            type="button"
            onClick={() => setScope("all")}
            className={`rounded px-2 py-0.5 ${
              scope === "all"
                ? "bg-[#EEF2FF] text-[#4338CA] font-semibold"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            All ({allPathUtrs.length})
          </button>
        </div>
      </div>

      <div className="space-y-2.5">
        <div>
          <label className="block text-[11.5px] font-medium text-slate-500 mb-1">
            Case ID
          </label>
          <input
            type="text"
            value={formCaseId}
            onChange={(e) => setFormCaseId(e.target.value)}
            className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-[13px] font-mono-tabular text-[#0F172A] focus:border-[#5B4FE9] focus:outline-none"
          />
        </div>

        <div>
          <label className="block text-[11.5px] font-medium text-slate-500 mb-1">
            Reason
          </label>
          <input
            type="text"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-[13px] text-[#0F172A] focus:border-[#5B4FE9] focus:outline-none"
          />
        </div>
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[11.5px] text-red-700">
          {errorMsg}
        </div>
      )}

      <div className="space-y-1.5">
        <button
          type="button"
          disabled={submitting}
          onClick={() => void handleExecuteBreakGlass()}
          className="w-full rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] py-2.5 text-[13px] font-semibold text-white shadow-xs transition-colors disabled:opacity-50"
        >
          {submitting ? "Verifying Signatures…" : "Execute Break-Glass"}
        </button>

        <button
          type="button"
          disabled={submitting}
          onClick={() => void handleSendToQueue()}
          className="w-full rounded-lg border border-slate-200 bg-white hover:bg-slate-50 py-1.5 text-[11.5px] font-medium text-slate-600 transition-colors"
        >
          Queue for Multi-Party Approvals
        </button>
      </div>

      {/* Decrypted Provenance Box */}
      {primaryResult && (
        <div
          className={`rounded-lg border p-3 text-[12px] ${
            primaryResult.status === "UNMASKED"
              ? "border-slate-200 bg-[#F8FAFC]"
              : "border-amber-200 bg-amber-50"
          }`}
        >
          <div className="text-[10.5px] font-bold uppercase tracking-wider text-slate-400">
            {primaryResult.status === "UNMASKED"
              ? "Decrypted Provenance"
              : "Legacy Clearing Hub Result"}
          </div>

          {primaryResult.status === "UNMASKED" &&
          primaryResult.decrypted_provenance ? (
            <div className="mt-1.5 space-y-1 text-slate-700">
              <div className="font-semibold text-[#0F172A]">
                Origin: {primaryResult.decrypted_provenance.home_branch_code} ·{" "}
                {primaryResult.decrypted_provenance.branch_district}
              </div>
              <div className="text-[11.5px] text-slate-600">
                Init: {primaryResult.decrypted_provenance.initiation_point_id} (
                {primaryResult.decrypted_provenance.initiation_district}) · Age:{" "}
                {primaryResult.decrypted_provenance.account_age_days}d
              </div>
              {primaryResult.decrypted_provenance.branch_district !==
                primaryResult.decrypted_provenance.initiation_district && (
                <div className="text-[11px] font-semibold text-[#DC2626]">
                  Geo-mismatch detected:{" "}
                  {primaryResult.decrypted_provenance.branch_district} ≠{" "}
                  {primaryResult.decrypted_provenance.initiation_district}
                </div>
              )}
              {primaryResult.audit_entry_hash && (
                <div className="pt-1 text-[11px] text-slate-400 font-mono-tabular">
                  sha256: {shortHash(primaryResult.audit_entry_hash, 6, 10)}
                </div>
              )}
            </div>
          ) : (
            <div className="mt-1.5 text-amber-900">
              <div className="font-semibold">STRIPPED_BY_LEGACY_HUB</div>
              <div className="text-[11px] mt-0.5">
                No encrypted provenance envelope present for{" "}
                <span className="font-mono">{primaryResult.utr_id}</span>. Switch
                to PROVENANCE mode to preserve origin metadata.
              </div>
              {primaryResult.audit_entry_hash && (
                <div className="pt-1 text-[11px] text-amber-700 font-mono-tabular">
                  sha256: {shortHash(primaryResult.audit_entry_hash, 6, 10)}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
