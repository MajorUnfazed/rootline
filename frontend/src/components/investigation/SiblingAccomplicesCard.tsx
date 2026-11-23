import type { HiddenSibling } from "../../types/api";
import { formatDeltaMs, formatINR } from "../../utils/format";

interface SiblingAccomplicesCardProps {
  siblings: HiddenSibling[];
  pivotedSibling: HiddenSibling | null;
  onPivotTrace: (sibling: HiddenSibling) => void;
  onClearPivot: () => void;
}

export function SiblingAccomplicesCard({
  siblings,
  pivotedSibling,
  onPivotTrace,
  onClearPivot,
}: SiblingAccomplicesCardProps) {
  const lead = pivotedSibling ?? siblings[0] ?? null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
          Sibling Accomplices
        </span>
        {pivotedSibling ? (
          <span className="rounded bg-[#EEF2FF] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#4338CA]">
            Pivoted
          </span>
        ) : (
          siblings.length > 0 && (
            <span className="rounded bg-[#EEF2FF] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#4338CA] font-mono-tabular">
              {siblings.length} found
            </span>
          )
        )}
      </div>

      {lead ? (
        <div className="mt-2.5 space-y-3">
          <div>
            <div className="text-[13.5px] font-bold text-[#0F172A] font-mono-tabular">
              K1 · {lead.utr_id}
            </div>
            <div className="mt-0.5 text-[12px] text-slate-500">
              {formatINR(lead.amount_paise)} via {lead.channel} ·{" "}
              {formatDeltaMs(lead.delta_ms)} from relay ({lead.origin_bank_id})
            </div>
          </div>

          {pivotedSibling ? (
            <button
              type="button"
              onClick={onClearPivot}
              className="w-full rounded-lg border border-[#5B4FE9] bg-[#EEF2FF] hover:bg-[#E0E7FF] py-2 text-[12.5px] font-semibold text-[#4338CA] transition-colors"
            >
              Return to Primary Trace
            </button>
          ) : (
            <button
              type="button"
              onClick={() => onPivotTrace(lead)}
              className="w-full rounded-lg border border-[#5B4FE9] bg-white hover:bg-[#EEF2FF] py-2 text-[12.5px] font-semibold text-[#4F46E5] transition-colors"
            >
              Pivot Trace
            </button>
          )}
        </div>
      ) : (
        <p className="mt-2 text-[12px] text-slate-500">
          No hidden co-conspirator payouts detected branching off intermediate
          relays in this trace.
        </p>
      )}
    </div>
  );
}
