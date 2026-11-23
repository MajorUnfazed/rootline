const inrFormatter = new Intl.NumberFormat("en-IN", {
  maximumFractionDigits: 0,
});

/** Format paise as authentic Indian Rupees, e.g. 10_000_000 -> "₹1,00,000" */
export function formatINR(paise: number): string {
  const rupees = Math.round(paise / 100);
  return `₹${inrFormatter.format(rupees)}`;
}

/** Format paise compactly in Lakhs / Crores / Thousands for graph edge badges */
export function formatINRCompact(paise: number): string {
  const rupees = paise / 100;
  if (rupees >= 10_000_000) {
    return `₹${(rupees / 10_000_000).toFixed(2)}Cr`;
  }
  if (rupees >= 100_000) {
    return `₹${(rupees / 100_000).toFixed(2).replace(/\.00$/, "")}L`;
  }
  if (rupees >= 1_000) {
    return `₹${(rupees / 1_000).toFixed(1).replace(/\.0$/, "")}k`;
  }
  return `₹${Math.round(rupees)}`;
}

/** Format epoch ms to HH:MM:SS (IST / local) */
export function formatClockTime(timestampMs: number): string {
  const d = new Date(timestampMs);
  return d.toLocaleTimeString("en-GB", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** Format epoch ms to HH:MM */
export function formatShortTime(timestampMs: number): string {
  const d = new Date(timestampMs);
  return d.toLocaleTimeString("en-GB", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Format SLA minutes as "42m", "1h 12m", or "1d 2h" */
export function formatSLA(minutes: number): string {
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 1440) {
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return m === 0 ? `${h}h` : `${h}h ${String(m).padStart(2, "0")}m`;
  }
  const d = Math.floor(minutes / 1440);
  const h = Math.floor((minutes % 1440) / 60);
  return h === 0 ? `${d}d` : `${d}d ${h}h`;
}

/** Truncate SHA-256 / HMAC hex hashes cleanly: 9f2c…a41e */
export function shortHash(hash: string, prefix = 4, suffix = 4): string {
  if (!hash) return "—";
  if (hash.length <= prefix + suffix + 2) return hash;
  return `${hash.slice(0, prefix)}…${hash.slice(-suffix)}`;
}

/** Format latency ms cleanly */
export function formatLatency(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} s`;
  if (ms < 10) return `${ms.toFixed(1)} ms`;
  return `${Math.round(ms)} ms`;
}

/** Format delta ms between two hops */
export function formatDeltaMs(deltaMs: number): string {
  const abs = Math.abs(deltaMs);
  if (abs < 60_000) return `${Math.round(abs / 1000)}s`;
  const mins = Math.round(abs / 60_000);
  if (mins < 60) return `+${mins} min`;
  return `+${(mins / 60).toFixed(1)} hr`;
}
