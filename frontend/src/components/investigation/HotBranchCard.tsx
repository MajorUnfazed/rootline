import { Lock } from "lucide-react";
import type { HotBranch } from "../../types/api";
import { formatINR } from "../../utils/format";

export function HotBranchCard({ branches }: { branches: HotBranch[] }) {
  if (branches.length === 0) {
    return (
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="flex items-center justify-between">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
            Hot Bank Branch
          </span>
          <Lock className="h-3.5 w-3.5 text-slate-400" />
        </div>
        <div className="mt-2 text-[13px] font-semibold text-slate-700">
          Privacy-blind (0 disclosures)
        </div>
        <p className="mt-1 text-[12px] leading-relaxed text-slate-500">
          Zero private branch records are visible before authorization. Execute
          2-of-3 Break-Glass below to decrypt origin branch intelligence.
        </p>
      </div>
    );
  }

  const top = branches[0];
  const mismatchPct = Math.round(top.district_mismatch_rate * 100);
  const ageScorePct = Math.max(
    12,
    Math.min(100, Math.round(((30 - Math.min(top.avg_account_age_days, 30)) / 30) * 100))
  );

  return (
    <div className="rounded-xl border border-[#FECDD3] bg-[#FFF5F6] p-4 shadow-[0_1px_2px_rgba(225,29,72,0.05)]">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-bold uppercase tracking-wider text-[#E11D48]">
          Hot Bank Branch
        </span>
        <span className="rounded bg-[#FFE4E6] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#BE123C] font-mono-tabular">
          Risk {(top.risk_score * 100).toFixed(0)}%
        </span>
      </div>

      <div className="mt-1.5 text-[15px] font-bold text-[#0F172A]">
        {top.home_branch_code} · {top.branch_district}
      </div>

      <div className="mt-3 space-y-2.5">
        <div>
          <div className="flex items-center justify-between text-[12px]">
            <span className="text-slate-600">District mismatch rate</span>
            <span className="font-bold text-[#0F172A] font-mono-tabular">
              {mismatchPct}%
            </span>
          </div>
          <div className="mt-1 h-1.5 w-full rounded-full bg-rose-200/70 overflow-hidden">
            <div
              className="h-full rounded-full bg-[#E11D48] transition-all duration-300"
              style={{ width: `${Math.max(mismatchPct, 8)}%` }}
            />
          </div>
        </div>

        <div>
          <div className="flex items-center justify-between text-[12px]">
            <span className="text-slate-600">Avg. account age</span>
            <span className="font-bold text-[#0F172A] font-mono-tabular">
              {top.avg_account_age_days} days
            </span>
          </div>
          <div className="mt-1 h-1.5 w-full rounded-full bg-rose-200/70 overflow-hidden">
            <div
              className="h-full rounded-full bg-[#FB7185] transition-all duration-300"
              style={{ width: `${ageScorePct}%` }}
            />
          </div>
        </div>
      </div>

      <div className="mt-3 pt-2.5 border-t border-rose-200/70 flex items-center justify-between text-[11px] text-rose-900/75 font-mono-tabular">
        <span>{top.flagged_utr_count} unmasked UTRs</span>
        <span>{formatINR(top.total_flagged_paise)}</span>
      </div>
    </div>
  );
}
