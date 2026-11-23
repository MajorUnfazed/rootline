import React, { useState } from "react";
import { X, PlusCircle, ArrowRightLeft } from "lucide-react";
import { api } from "../../api/client";
import type { ScenariosMap, WorkbenchCase } from "../../types/api";
import { useWorkbench } from "../../context/WorkbenchContext";

interface NewCaseModalProps {
  scenarios: ScenariosMap;
  onClose: () => void;
  onCaseCreated: (created: WorkbenchCase) => void;
}

export function NewCaseModal({
  scenarios,
  onClose,
  onCaseCreated,
}: NewCaseModalProps) {
  const { officerId, switchMode, notify, refreshSystem } = useWorkbench();
  const [tab, setTab] = useState<"case" | "transfer">("case");

  const defaultSuspect =
    scenarios.mule_ring_br042?.suspect_hash ?? "";
  const defaultAnchorTime =
    scenarios.mule_ring_br042?.anchor_time_ms ?? 1_795_332_000_000;

  // Create Case state
  const [title, setTitle] = useState("");
  const [typology, setTypology] = useState("Mule Ring");
  const [risk, setRisk] = useState("HIGH");
  const [exposureRupees, setExposureRupees] = useState("250000");
  const [suspectHash, setSuspectHash] = useState(defaultSuspect);
  const [notes, setNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Live Transfer Ingest state
  const [utrId, setUtrId] = useState(
    `UTR-LIVE-${Math.floor(1000 + Math.random() * 9000)}`
  );
  const [fromAcc, setFromAcc] = useState("BANKA-ACC-000001");
  const [toAcc, setToAcc] = useState("BANKB-ACC-000002");
  const [transferRupees, setTransferRupees] = useState("45000");
  const [channel, setChannel] = useState("IMPS");
  const [initPoint, setInitPoint] = useState("IMPS-CHN-901");
  const [ingestResult, setIngestResult] = useState<{
    utr_id: string;
    switch_mode: string;
    has_provenance_blob: boolean;
  } | null>(null);

  async function handleCreateCase(e: React.FormEvent) {
    e.preventDefault();
    if (!title.trim() || !suspectHash.trim()) {
      notify("Provide a case title and suspect account hash", "error");
      return;
    }
    setSubmitting(true);
    try {
      const created = await api.createCase({
        title: title.trim(),
        typology,
        risk,
        exposure_paise: Math.max(100, Math.round(Number(exposureRupees) * 100)),
        owner: officerId,
        suspect_hash: suspectHash.trim(),
        anchor_time_ms: defaultAnchorTime,
        notes: notes.trim(),
      });
      notify(`Created ${created.case_id} (${created.title})`, "success");
      onCaseCreated(created);
      onClose();
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to create case",
        "error"
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleIngestTransfer(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    try {
      const res = await api.ingestTransfer({
        utr_id: utrId.trim(),
        from_account_id: fromAcc.trim(),
        to_account_id: toAcc.trim(),
        amount_paise: Math.max(100, Math.round(Number(transferRupees) * 100)),
        timestamp_ms: defaultAnchorTime + 60_000,
        channel,
        initiation_point_id: initPoint.trim(),
      });
      setIngestResult({
        utr_id: res.utr_id,
        switch_mode: res.switch_mode,
        has_provenance_blob: res.has_provenance_blob,
      });
      notify(
        `Ingested ${res.utr_id} (${
          res.has_provenance_blob ? "AES-256-GCM encrypted" : "LEGACY stripped"
        })`,
        "success"
      );
      await refreshSystem();
    } catch (err) {
      notify(
        err instanceof Error ? err.message : "Failed to ingest transfer",
        "error"
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-[1px]">
      <div className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setTab("case")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                tab === "case"
                  ? "bg-[#EEF2FF] text-[#4338CA]"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              <PlusCircle className="h-3.5 w-3.5" />
              New AML Case
            </button>
            <button
              type="button"
              onClick={() => setTab("transfer")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                tab === "transfer"
                  ? "bg-[#EEF2FF] text-[#4338CA]"
                  : "text-slate-500 hover:text-slate-800"
              }`}
            >
              <ArrowRightLeft className="h-3.5 w-3.5" />
              Ingest Live Transfer
            </button>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {tab === "case" ? (
          <form onSubmit={handleCreateCase} className="p-6 space-y-4">
            <div>
              <label className="block text-xs font-semibold text-slate-600 mb-1">
                Case Title
              </label>
              <input
                type="text"
                required
                placeholder="e.g. Chennai IMPS Mule Funnel"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm focus:border-[#5B4FE9] focus:outline-none"
              />
            </div>

            <div className="grid grid-cols-3 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Typology
                </label>
                <select
                  value={typology}
                  onChange={(e) => setTypology(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm bg-white"
                >
                  <option value="Mule Ring">Mule Ring</option>
                  <option value="Split & Recombine">Split &amp; Recombine</option>
                  <option value="Round-Trip Cycle">Round-Trip Cycle</option>
                  <option value="Supernode Refund">Supernode Refund</option>
                  <option value="Commingled Salary">Commingled Salary</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Risk
                </label>
                <select
                  value={risk}
                  onChange={(e) => setRisk(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm bg-white"
                >
                  <option value="CRITICAL">CRITICAL</option>
                  <option value="HIGH">HIGH</option>
                  <option value="MEDIUM">MEDIUM</option>
                  <option value="LOW">LOW</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Exposure (₹)
                </label>
                <input
                  type="number"
                  min={1}
                  required
                  value={exposureRupees}
                  onChange={(e) => setExposureRupees(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm font-mono-tabular"
                />
              </div>
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-600 mb-1">
                Suspect Account Hash (Blind Graph Anchor)
              </label>
              <input
                type="text"
                required
                value={suspectHash}
                onChange={(e) => setSuspectHash(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
              />
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-600 mb-1">
                Analyst Notes
              </label>
              <textarea
                rows={2}
                placeholder="Initial alert trigger or STR reference..."
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </div>

            <div className="flex justify-end gap-2.5 pt-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="rounded-lg bg-[#5B4FE9] px-4 py-2 text-xs font-semibold text-white hover:bg-[#4F46E5] disabled:opacity-50"
              >
                {submitting ? "Creating..." : "Create Case"}
              </button>
            </div>
          </form>
        ) : (
          <form onSubmit={handleIngestTransfer} className="p-6 space-y-4">
            <div className="rounded-lg border border-indigo-100 bg-indigo-50/70 px-3.5 py-2.5 text-xs text-indigo-900">
              Active ClearingSwitch mode:{" "}
              <strong className="font-mono">{switchMode}</strong> —{" "}
              {switchMode === "PROVENANCE"
                ? "origin branch & initiation metadata will be AES-256-GCM encrypted."
                : "legacy hub will strip encrypted provenance."}
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  UTR ID
                </label>
                <input
                  type="text"
                  required
                  value={utrId}
                  onChange={(e) => setUtrId(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Amount (₹)
                </label>
                <input
                  type="number"
                  min={1}
                  required
                  value={transferRupees}
                  onChange={(e) => setTransferRupees(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  From Account ID
                </label>
                <input
                  type="text"
                  required
                  value={fromAcc}
                  onChange={(e) => setFromAcc(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  To Account ID
                </label>
                <input
                  type="text"
                  required
                  value={toAcc}
                  onChange={(e) => setToAcc(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Channel
                </label>
                <select
                  value={channel}
                  onChange={(e) => setChannel(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-xs bg-white"
                >
                  <option value="IMPS">IMPS</option>
                  <option value="UPI">UPI</option>
                  <option value="NEFT">NEFT</option>
                  <option value="ATM_OUT">ATM_OUT</option>
                  <option value="COUNTER">COUNTER</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">
                  Initiation Point
                </label>
                <input
                  type="text"
                  required
                  value={initPoint}
                  onChange={(e) => setInitPoint(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs font-mono-tabular"
                />
              </div>
            </div>

            {ingestResult && (
              <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900 font-mono-tabular">
                Ingested {ingestResult.utr_id} · mode={ingestResult.switch_mode} ·
                encrypted_blob={String(ingestResult.has_provenance_blob)}
              </div>
            )}

            <div className="flex justify-end gap-2.5 pt-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"
              >
                Close
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="rounded-lg bg-[#5B4FE9] px-4 py-2 text-xs font-semibold text-white hover:bg-[#4F46E5] disabled:opacity-50"
              >
                {submitting ? "Ingesting..." : "Ingest Transfer"}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
