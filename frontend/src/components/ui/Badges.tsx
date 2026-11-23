import type { RiskLevel } from "../../types/api";

export function RiskBadge({ risk }: { risk: RiskLevel | string }) {
  const upper = risk.toUpperCase();
  const styles: Record<string, string> = {
    CRITICAL: "bg-[#FEE2E2] text-[#DC2626]",
    HIGH: "bg-[#FFE4E6] text-[#E11D48]",
    MEDIUM: "bg-[#FEF3C7] text-[#B45309]",
    LOW: "bg-[#DCFCE7] text-[#15803D]",
  };
  return (
    <span
      className={`inline-flex items-center rounded-md px-2.5 py-0.5 text-[11px] font-semibold tracking-wide uppercase ${
        styles[upper] ?? "bg-slate-100 text-slate-700"
      }`}
    >
      {upper}
    </span>
  );
}

export function TonePill({
  label,
  tone,
}: {
  label: string;
  tone: "critical" | "warning" | "info" | "success" | "neutral";
}) {
  const styles: Record<typeof tone, string> = {
    critical: "bg-[#FEE2E2] text-[#DC2626]",
    warning: "bg-[#FEF3C7] text-[#B45309]",
    info: "bg-[#EEF2FF] text-[#4338CA]",
    success: "bg-[#DCFCE7] text-[#15803D]",
    neutral: "bg-slate-100 text-slate-600",
  };
  return (
    <span
      className={`inline-flex items-center rounded-md px-2.5 py-0.5 text-[11px] font-semibold tracking-wide ${styles[tone]}`}
    >
      {label}
    </span>
  );
}

export function AuditChainPill({
  valid,
  verbose = false,
  onClick,
}: {
  valid: boolean;
  verbose?: boolean;
  onClick?: () => void;
}) {
  const label = valid
    ? verbose
      ? "SHA-256 AUDIT CHAIN VERIFIED"
      : "AUDIT CHAIN VERIFIED"
    : "AUDIT CHAIN TAMPERED";

  return (
    <button
      type="button"
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-semibold tracking-wide transition ${
        valid
          ? "border-[#BBF7D0] bg-[#F0FDF4] text-[#15803D] hover:bg-[#DCFCE7]"
          : "border-[#FECACA] bg-[#FEF2F2] text-[#DC2626] hover:bg-[#FEE2E2]"
      }`}
      title="Click to inspect SHA-256 Audit Ledger"
    >
      <span
        className={`h-1.5 w-1.5 rounded-full ${
          valid ? "bg-[#16A34A]" : "bg-[#DC2626]"
        }`}
      />
      {label}
    </button>
  );
}
