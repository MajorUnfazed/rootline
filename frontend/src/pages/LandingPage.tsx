import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowRight,
  ShieldCheck,
  GitBranch,
  KeyRound,
  Lock,
  Unlock,
  CheckCircle2,
  XCircle,
  Zap,
  Layers,
  Activity,
  Github,
  Play,
  Terminal,
} from "lucide-react";
import { api } from "../api/client";
import type { HealthResponse } from "../types/api";
import { useWorkbench } from "../context/WorkbenchContext";

const LIVE_SCENARIOS = [
  {
    caseId: "CASE-2041",
    title: "Mule Ring BR042",
    risk: "CRITICAL",
    typology: "4-Hop Cold Relay + K1 Accomplice",
    summary:
      "Stolen funds hop across BANK_A → BANK_B → BANK_C in minutes while hiding a parallel sibling accomplice funded from the same origin branch.",
    highlight: "Best for the 60s guided walkthrough",
  },
  {
    caseId: "CASE-2038",
    title: "Split & Recombine",
    risk: "HIGH",
    typology: "Structured Smurfing",
    summary:
      "Four structured cold transfers split across intermediary accounts and converge back into a single suspect account inside 15 minutes.",
    highlight: "Multi-path flow attribution",
  },
  {
    caseId: "CASE-2036",
    title: "Round-Trip Cycle",
    risk: "HIGH",
    typology: "Cross-Bank Layering Loop",
    summary:
      "Rapid A → B → C → A fund cycling designed to obscure source of funds across three distinct bank ledgers.",
    highlight: "Automated cycle detection",
  },
  {
    caseId: "CASE-2031",
    title: "Supernode Refund",
    risk: "MEDIUM",
    typology: "High-Degree Noise Pruning",
    summary:
      "Separates a legitimate 750+ degree merchant/payment-gateway hub from a parallel cold mule inflow without graph explosion.",
    highlight: "Zero-explosion supernode stop",
  },
] as const;

const PIPELINE_STEPS = [
  {
    num: "01",
    title: "Privacy-Blind Clearing Switch",
    module: "simulator/switch.py",
    icon: Lock,
    description:
      "Accounts are pseudonymized via salted HMAC-SHA256 before entering the consortium graph. Each UTR's origin branch and initiation metadata are sealed inside an AES-256-GCM envelope bound to the UTR ID.",
  },
  {
    num: "02",
    title: "Temporal Beam Search Engine",
    module: "graph_engine/traversal.py",
    icon: GitBranch,
    description:
      "Runs sub-second reverse tracing, forward contagion, meet-in-the-middle bridging, and multi-suspect campaign fusion — pruning high-degree merchant supernodes and uncovering K1 hidden sibling accomplices.",
  },
  {
    num: "03",
    title: "2-of-3 Quorum Break-Glass",
    module: "Backend/crypto_vault.py",
    icon: KeyRound,
    description:
      "No bank or investigator can unilaterally unmask customer origin branches. Decrypting flagged UTRs requires cryptographic approvals from at least 2 of 3 independent keyholders (Bank Fraud Officer, RBI Regulator, Cybercrime IO).",
  },
  {
    num: "04",
    title: "SHA-256 Audit Chain & STR",
    module: "Backend/audit_log.py",
    icon: ShieldCheck,
    description:
      "Every clearing mode change, unmask approval, and decryption event is appended to a thread-safe SHA-256 hash chain with one-click integrity verification and FIU-IND STR JSON export.",
  },
] as const;

export function LandingPage() {
  const navigate = useNavigate();
  const { startTour } = useWorkbench();
  const [liveHealth, setLiveHealth] = useState<HealthResponse | null>(null);
  const [previewUnmasked, setPreviewUnmasked] = useState(false);

  useEffect(() => {
    let active = true;
    api
      .getHealth()
      .then((h) => {
        if (active) setLiveHealth(h);
      })
      .catch(() => {
        // Fallback stats stay visible while backend warms up
      });
    return () => {
      active = false;
    };
  }, []);

  function launchGuidedDemo(caseId = "CASE-2041") {
    startTour(1);
    navigate(`/investigation?case=${encodeURIComponent(caseId)}&tour=1`);
  }

  const txCount = liveHealth?.database_stats.transaction_edges ?? 15675;
  const acctCount = liveHealth?.database_stats.bank_accounts ?? 1200;

  return (
    <div className="min-h-screen bg-[#F8FAFC] text-[#0F172A]">
      {/* Sticky Dark Top Nav */}
      <header className="sticky top-0 z-40 bg-[#0F1422]/95 backdrop-blur-md border-b border-white/10">
        <div className="max-w-6xl mx-auto px-5 sm:px-6 h-16 flex items-center justify-between gap-4">
          <a href="#top" className="inline-flex items-center gap-2.5 shrink-0">
            <img
              src="/logo-full.jpg"
              alt="Zescue"
              className="h-8 sm:h-9 w-auto rounded-md object-contain"
            />
          </a>

          <nav className="hidden md:flex items-center gap-6 text-[13px] font-medium text-slate-300">
            <a href="#problem" className="hover:text-white transition-colors">
              The Problem
            </a>
            <a
              href="#how-it-works"
              className="hover:text-white transition-colors"
            >
              How It Works
            </a>
            <a href="#scenarios" className="hover:text-white transition-colors">
              Live Scenarios
            </a>
            <a
              href="#architecture"
              className="hover:text-white transition-colors"
            >
              Architecture
            </a>
          </nav>

          <div className="flex items-center gap-2.5">
            <a
              href="https://github.com/MajorUnfazed/rootline"
              target="_blank"
              rel="noreferrer"
              className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-[12.5px] font-medium text-slate-200 hover:bg-white/10 hover:text-white transition"
            >
              <Github className="h-3.5 w-3.5" />
              GitHub
            </a>
            <button
              type="button"
              onClick={() => launchGuidedDemo("CASE-2041")}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] px-3.5 py-2 text-[12.5px] font-semibold text-white shadow-sm transition"
            >
              Try Live Demo
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </header>

      {/* HERO SECTION */}
      <section
        id="top"
        className="relative overflow-hidden bg-[#0F1422] text-white border-b border-white/10"
      >
        {/* Subtle background grid & indigo glow */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 opacity-[0.14]"
          style={{
            backgroundImage:
              "linear-gradient(to right, rgba(148,163,184,0.22) 1px, transparent 1px), linear-gradient(to bottom, rgba(148,163,184,0.22) 1px, transparent 1px)",
            backgroundSize: "44px 44px",
          }}
        />
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -top-32 right-0 h-[480px] w-[520px] rounded-full bg-[#5B4FE9]/25 blur-[110px]"
        />

        <div className="relative max-w-6xl mx-auto px-5 sm:px-6 pt-14 pb-16 lg:pt-20 lg:pb-22">
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-8 items-center">
            {/* Left Copy */}
            <div className="lg:col-span-7 space-y-6">
              <div className="inline-flex items-center gap-2 rounded-full border border-indigo-400/30 bg-indigo-500/10 px-3.5 py-1 text-[12px] font-medium text-indigo-200">
                <span
                  className={`h-2 w-2 rounded-full ${
                    liveHealth ? "bg-emerald-400" : "bg-indigo-400 animate-pulse"
                  }`}
                />
                <span>
                  Live 3-Bank Consortium Sandbox · BANK_A / BANK_B / BANK_C
                </span>
              </div>

              <h1 className="text-3xl sm:text-5xl font-bold tracking-tight leading-[1.1] text-white">
                Trace cross-bank mule rings in milliseconds.{" "}
                <span className="text-indigo-300">
                  Without exposing customer KYC.
                </span>
              </h1>

              <p className="text-[15.5px] sm:text-[17px] leading-relaxed text-slate-300 max-w-2xl">
                When fraud moves across UPI &amp; IMPS, funds hop across 3–5
                banks in minutes while legacy clearing hubs strip origin
                metadata and privacy laws block raw ledger sharing.{" "}
                <strong className="text-white font-semibold">Zescue</strong>{" "}
                traces a privacy-blind temporal graph with{" "}
                <code className="font-mono-tabular text-indigo-200 text-[14px]">
                  AES-256-GCM
                </code>{" "}
                provenance envelopes and{" "}
                <strong className="text-white font-semibold">
                  2-of-3 quorum break-glass unmasking
                </strong>
                .
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <button
                  type="button"
                  onClick={() => launchGuidedDemo("CASE-2041")}
                  className="inline-flex items-center gap-2 rounded-xl bg-[#5B4FE9] hover:bg-[#4F46E5] px-5 py-3 text-[14px] font-semibold text-white shadow-lg shadow-indigo-950/50 transition"
                >
                  <Play className="h-4 w-4 fill-current" />
                  Start 60-Second Guided Demo
                </button>
                <button
                  type="button"
                  onClick={() => navigate("/app")}
                  className="inline-flex items-center gap-2 rounded-xl border border-white/15 bg-white/5 hover:bg-white/10 px-5 py-3 text-[14px] font-semibold text-slate-100 transition"
                >
                  Open Command Center
                  <ArrowRight className="h-4 w-4" />
                </button>
              </div>

              <p className="text-[12.5px] text-slate-400">
                No login required · Runs live against the FastAPI temporal graph
                engine &amp; cryptographic vault.
              </p>
            </div>

            {/* Right Interactive Concept Card */}
            <div className="lg:col-span-5">
              <div className="rounded-2xl border border-white/12 bg-[#141B2D]/95 p-5 shadow-2xl space-y-4">
                <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-3">
                  <div className="flex items-center gap-2">
                    <Activity className="h-4 w-4 text-indigo-400" />
                    <span className="text-[12px] font-semibold uppercase tracking-wider text-slate-300">
                      Live Trace Preview · CASE-2041
                    </span>
                  </div>
                  <span className="rounded-full bg-emerald-500/15 border border-emerald-400/30 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-300 font-mono-tabular">
                    {previewUnmasked ? "2-of-3 UNMASKED" : "BLIND GRAPH"}
                  </span>
                </div>

                {/* 4-Hop Visual Chain */}
                <div className="space-y-2.5 font-mono-tabular text-[12px]">
                  <div
                    className={`rounded-xl border p-3 transition-colors ${
                      previewUnmasked
                        ? "border-emerald-400/50 bg-emerald-500/10"
                        : "border-indigo-400/40 bg-indigo-500/10"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-white">
                        Hop 1 · Origin (BANK_A)
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 text-[11px] font-semibold ${
                          previewUnmasked
                            ? "text-emerald-300"
                            : "text-indigo-200"
                        }`}
                      >
                        {previewUnmasked ? (
                          <>
                            <Unlock className="h-3 w-3" /> BANKA-BR042 · Chennai
                          </>
                        ) : (
                          <>
                            <Lock className="h-3 w-3" /> AES-256-GCM Sealed
                          </>
                        )}
                      </span>
                    </div>
                    <div className="mt-1 text-slate-400 text-[11px]">
                      hash: 8a1f···e90c → ₹9,90,000 via IMPS · 09:14:02
                    </div>
                  </div>

                  <div className="flex justify-center text-indigo-400/70 text-[11px]">
                    ↓ +2m 18s · cold-edge score 0.96
                  </div>

                  <div className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-200">
                        Hop 2–3 · Cross-Bank Relays
                      </span>
                      <span className="text-slate-400 text-[11px]">
                        BANK_B → BANK_C
                      </span>
                    </div>
                    <div className="mt-1 text-slate-400 text-[11px]">
                      Zero raw names/KYC shared · K1 sibling accomplice flagged
                    </div>
                  </div>

                  <div className="flex justify-center text-indigo-400/70 text-[11px]">
                    ↓ +4m 05s · supernodes pruned
                  </div>

                  <div className="rounded-xl border border-red-400/35 bg-red-500/10 p-3">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-red-200">
                        Hop 4 · Flagged Suspect
                      </span>
                      <span className="text-red-300 font-semibold text-[11px]">
                        94.2% Confidence
                      </span>
                    </div>
                    <div className="mt-1 text-red-200/70 text-[11px]">
                      Traced across {txCount.toLocaleString("en-IN")} edges in
                      milliseconds
                    </div>
                  </div>
                </div>

                {/* Interactive Mini Toggle */}
                <div className="pt-1 flex items-center justify-between gap-3 border-t border-white/10">
                  <button
                    type="button"
                    onClick={() => setPreviewUnmasked((v) => !v)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/40 bg-indigo-500/15 hover:bg-indigo-500/25 px-3 py-1.5 text-[12px] font-semibold text-indigo-100 transition"
                  >
                    <KeyRound className="h-3.5 w-3.5" />
                    {previewUnmasked
                      ? "Re-seal Envelope"
                      : "Preview 2-of-3 Unmask"}
                  </button>
                  <button
                    type="button"
                    onClick={() => launchGuidedDemo("CASE-2041")}
                    className="text-[12px] font-semibold text-indigo-300 hover:text-white inline-flex items-center gap-1 transition"
                  >
                    Run it live
                    <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* Live Telemetry Proof Strip */}
          <div className="mt-12 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
            {[
              {
                value: txCount.toLocaleString("en-IN"),
                label: "Seeded Ledger Edges",
              },
              {
                value: acctCount.toLocaleString("en-IN"),
                label: "Pseudonymized Accts",
              },
              { value: "3 Banks", label: "Consortium Nodes" },
              { value: "AES-256", label: "GCM Provenance" },
              { value: "2-of-3", label: "Quorum Break-Glass" },
              { value: "SHA-256", label: "Chained Audit Log" },
            ].map((stat) => (
              <div
                key={stat.label}
                className="rounded-xl border border-white/10 bg-white/[0.04] px-4 py-3"
              >
                <div className="text-[18px] font-bold text-white font-mono-tabular">
                  {stat.value}
                </div>
                <div className="mt-0.5 text-[11.5px] text-slate-400">
                  {stat.label}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* THE PROBLEM VS ZESCUE */}
      <section id="problem" className="max-w-6xl mx-auto px-5 sm:px-6 py-16">
        <div className="max-w-2xl">
          <div className="text-[12px] font-bold uppercase tracking-wider text-[#5B4FE9]">
            The Fintech &amp; Cyber Blind Spot
          </div>
          <h2 className="mt-2 text-2xl sm:text-3xl font-bold tracking-tight text-[#0F172A]">
            Why cross-bank mule rings outrun legacy AML
          </h2>
          <p className="mt-3 text-[15px] text-slate-600 leading-relaxed">
            Instant rails settle in seconds, but investigations still stop at
            bank boundaries. Each bank only sees its own slice of the ledger,
            and legacy clearing hubs drop origin provenance along the way.
          </p>
        </div>

        <div className="mt-8 grid grid-cols-1 md:grid-cols-2 gap-6">
          {/* Legacy Clearing Hub */}
          <div className="rounded-2xl border border-amber-200/80 bg-white p-6 shadow-xs">
            <div className="inline-flex items-center gap-2 rounded-full bg-amber-50 border border-amber-200 px-3 py-1 text-[11.5px] font-semibold text-amber-800">
              <XCircle className="h-3.5 w-3.5" />
              LEGACY CLEARING HUB
            </div>
            <h3 className="mt-4 text-lg font-bold text-[#0F172A]">
              Origin metadata stripped at Hop 1
            </h3>
            <ul className="mt-4 space-y-3 text-[14px] text-slate-600">
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-amber-500 shrink-0" />
                <span>
                  Receiving banks only see the clearing hub — origin branch and
                  initiation point are lost once funds cross institutions.
                </span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-amber-500 shrink-0" />
                <span>
                  Naive reverse graph searches explode on high-degree merchants
                  and payment gateways, drowning analysts in false positives.
                </span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-amber-500 shrink-0" />
                <span>
                  Cross-bank evidence requires manual emails, PDFs, and days of
                  delay — long after mule accounts cash out.
                </span>
              </li>
            </ul>
          </div>

          {/* Zescue Provenance Protocol */}
          <div className="rounded-2xl border border-[#C7D2FE] bg-white p-6 shadow-xs ring-1 ring-[#5B4FE9]/10">
            <div className="inline-flex items-center gap-2 rounded-full bg-[#EEF2FF] border border-[#C7D2FE] px-3 py-1 text-[11.5px] font-semibold text-[#4338CA]">
              <CheckCircle2 className="h-3.5 w-3.5" />
              ZESCUE PROVENANCE PROTOCOL
            </div>
            <h3 className="mt-4 text-lg font-bold text-[#0F172A]">
              Blind graph speed + cryptographic governance
            </h3>
            <ul className="mt-4 space-y-3 text-[14px] text-slate-600">
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-[#5B4FE9] shrink-0" />
                <span>
                  Origin branch metadata stays sealed in per-UTR{" "}
                  <code className="font-mono-tabular text-[13px] text-slate-800">
                    AES-256-GCM
                  </code>{" "}
                  envelopes; the graph engine never touches raw customer PII.
                </span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-[#5B4FE9] shrink-0" />
                <span>
                  Temporal beam search scores time decay, amount conservation,
                  and cold-edge novelty while auto-pruning merchant supernodes.
                </span>
              </li>
              <li className="flex items-start gap-2.5">
                <span className="mt-1 h-1.5 w-1.5 rounded-full bg-[#5B4FE9] shrink-0" />
                <span>
                  2-of-3 quorum break-glass decrypts only flagged UTRs and logs
                  every action to a verifiable SHA-256 audit chain.
                </span>
              </li>
            </ul>
          </div>
        </div>
      </section>

      {/* HOW IT WORKS IN REAL TIME */}
      <section
        id="how-it-works"
        className="bg-white border-y border-slate-200/80 py-16"
      >
        <div className="max-w-6xl mx-auto px-5 sm:px-6">
          <div className="flex flex-col md:flex-row md:items-end justify-between gap-4">
            <div className="max-w-2xl">
              <div className="text-[12px] font-bold uppercase tracking-wider text-[#5B4FE9]">
                Under The Hood
              </div>
              <h2 className="mt-2 text-2xl sm:text-3xl font-bold tracking-tight text-[#0F172A]">
                How Zescue works in real time
              </h2>
              <p className="mt-3 text-[15px] text-slate-600">
                Every stage below is wired live to the backend — nothing is
                mocked or static. You can test both{" "}
                <span className="font-semibold text-[#4338CA]">PROVENANCE</span>{" "}
                and{" "}
                <span className="font-semibold text-amber-700">LEGACY</span>{" "}
                modes directly inside the workbench.
              </p>
            </div>
            <button
              type="button"
              onClick={() => launchGuidedDemo("CASE-2041")}
              className="self-start md:self-auto inline-flex items-center gap-2 rounded-xl bg-[#0F1422] hover:bg-slate-800 px-4 py-2.5 text-[13px] font-semibold text-white transition"
            >
              Walk through all 4 stages live
              <ArrowRight className="h-4 w-4" />
            </button>
          </div>

          <div className="mt-10 grid grid-cols-1 md:grid-cols-2 gap-5">
            {PIPELINE_STEPS.map((step) => {
              const Icon = step.icon;
              return (
                <div
                  key={step.num}
                  className="rounded-2xl border border-slate-200 bg-[#F8FAFC] p-6 flex flex-col justify-between"
                >
                  <div>
                    <div className="flex items-center justify-between gap-3">
                      <div className="inline-flex items-center gap-2.5">
                        <span className="h-9 w-9 rounded-xl bg-[#EEF2FF] border border-[#C7D2FE] text-[#4338CA] flex items-center justify-center">
                          <Icon className="h-4 w-4" />
                        </span>
                        <span className="text-[12px] font-bold font-mono-tabular text-[#5B4FE9]">
                          STAGE {step.num}
                        </span>
                      </div>
                      <span className="rounded-md bg-white border border-slate-200 px-2.5 py-0.5 text-[11px] font-mono-tabular text-slate-500">
                        {step.module}
                      </span>
                    </div>
                    <h3 className="mt-4 text-[17px] font-bold text-[#0F172A]">
                      {step.title}
                    </h3>
                    <p className="mt-2 text-[14px] leading-relaxed text-slate-600">
                      {step.description}
                    </p>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* LIVE INTERACTIVE SCENARIOS */}
      <section id="scenarios" className="max-w-6xl mx-auto px-5 sm:px-6 py-16">
        <div className="max-w-2xl">
          <div className="text-[12px] font-bold uppercase tracking-wider text-[#5B4FE9]">
            Try It Yourself
          </div>
          <h2 className="mt-2 text-2xl sm:text-3xl font-bold tracking-tight text-[#0F172A]">
            Jump straight into a live fraud investigation
          </h2>
          <p className="mt-3 text-[15px] text-slate-600">
            Pick any seeded consortium case below. Each opens the live React
            Flow graph, runs the temporal engine in real time, and lets you
            trigger 2-of-3 break-glass unmasking.
          </p>
        </div>

        <div className="mt-8 grid grid-cols-1 md:grid-cols-2 gap-5">
          {LIVE_SCENARIOS.map((sc) => (
            <button
              key={sc.caseId}
              type="button"
              onClick={() => launchGuidedDemo(sc.caseId)}
              className="group text-left rounded-2xl border border-slate-200 bg-white hover:border-[#5B4FE9] hover:shadow-md p-6 transition-all flex flex-col justify-between"
            >
              <div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[12px] font-bold font-mono-tabular text-slate-500">
                    {sc.caseId} · {sc.typology}
                  </span>
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-[10.5px] font-bold ${
                      sc.risk === "CRITICAL"
                        ? "bg-red-50 text-red-700 border border-red-200"
                        : sc.risk === "HIGH"
                        ? "bg-amber-50 text-amber-700 border border-amber-200"
                        : "bg-indigo-50 text-indigo-700 border border-indigo-200"
                    }`}
                  >
                    {sc.risk}
                  </span>
                </div>
                <h3 className="mt-2.5 text-[18px] font-bold text-[#0F172A] group-hover:text-[#5B4FE9] transition-colors">
                  {sc.title}
                </h3>
                <p className="mt-2 text-[13.5px] leading-relaxed text-slate-600">
                  {sc.summary}
                </p>
              </div>
              <div className="mt-5 pt-3.5 border-t border-slate-100 flex items-center justify-between text-[12.5px]">
                <span className="text-slate-500 font-medium">
                  {sc.highlight}
                </span>
                <span className="inline-flex items-center gap-1 font-semibold text-[#5B4FE9] group-hover:translate-x-0.5 transition-transform">
                  Trace Live
                  <ArrowRight className="h-3.5 w-3.5" />
                </span>
              </div>
            </button>
          ))}
        </div>
      </section>

      {/* ARCHITECTURE & STACK */}
      <section
        id="architecture"
        className="bg-[#0F1422] text-white border-t border-white/10 py-16"
      >
        <div className="max-w-6xl mx-auto px-5 sm:px-6">
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-center">
            <div className="lg:col-span-7 space-y-4">
              <div className="inline-flex items-center gap-2 text-[12px] font-bold uppercase tracking-wider text-indigo-300">
                <Layers className="h-4 w-4" />
                Built for Fintech, Risk &amp; Cyber Teams
              </div>
              <h2 className="text-2xl sm:text-3xl font-bold tracking-tight">
                Real cryptography. Real graph algorithms. Zero black-box magic.
              </h2>
              <p className="text-[15px] text-slate-300 leading-relaxed">
                Zescue separates private bank KYC tables from the blind
                consortium graph, runs deterministic temporal beam search with
                4 investigation modes (Reverse, Forward, Bridge, Campaign), and
                enforces cryptographic 2-of-3 break-glass governance backed by
                end-to-end automated tests.
              </p>

              <div className="flex flex-wrap gap-2 pt-2">
                {[
                  "Python + FastAPI",
                  "Temporal Beam Search",
                  "AES-256-GCM / HMAC-SHA256",
                  "2-of-3 Quorum Signatures",
                  "SHA-256 Hash-Chained Audit",
                  "React + TypeScript + React Flow",
                  "SQLite Blind Graph",
                ].map((tech) => (
                  <span
                    key={tech}
                    className="rounded-lg border border-white/12 bg-white/[0.05] px-3 py-1.5 text-[12px] font-mono-tabular text-slate-200"
                  >
                    {tech}
                  </span>
                ))}
              </div>
            </div>

            <div className="lg:col-span-5 rounded-2xl border border-white/12 bg-white/[0.04] p-6 space-y-4">
              <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-indigo-300">
                <Zap className="h-4 w-4" />
                Ready in 60 seconds
              </div>
              <p className="text-[14px] text-slate-300 leading-relaxed">
                Launch the guided walkthrough to trace a live 4-hop mule ring,
                test 1-of-3 rejection vs. 2-of-3 decryption, and verify the
                SHA-256 audit log yourself.
              </p>
              <div className="flex flex-col sm:flex-row gap-2.5 pt-1">
                <button
                  type="button"
                  onClick={() => launchGuidedDemo("CASE-2041")}
                  className="flex-1 inline-flex items-center justify-center gap-2 rounded-xl bg-[#5B4FE9] hover:bg-[#4F46E5] px-4 py-2.5 text-[13.5px] font-semibold text-white transition"
                >
                  Start Guided Demo
                  <ArrowRight className="h-4 w-4" />
                </button>
                <a
                  href="https://github.com/MajorUnfazed/rootline"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center justify-center gap-2 rounded-xl border border-white/15 bg-white/5 hover:bg-white/10 px-4 py-2.5 text-[13.5px] font-semibold text-white transition"
                >
                  <Terminal className="h-4 w-4" />
                  Source Code
                </a>
              </div>
            </div>
          </div>

          {/* Footer */}
          <footer className="mt-14 pt-8 border-t border-white/10 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4 text-[12.5px] text-slate-400">
            <div className="flex items-center gap-3">
              <img
                src="/logo.jpg"
                alt="Zescue"
                className="h-6 w-6 rounded object-cover"
              />
              <span>
                <strong className="text-slate-200 font-semibold">Zescue</strong>{" "}
                · Privacy-Preserving Cross-Bank AML Provenance Engine
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-4">
              <button
                type="button"
                onClick={() => navigate("/app")}
                className="hover:text-white transition-colors"
              >
                Command Center
              </button>
              <button
                type="button"
                onClick={() => navigate("/investigation")}
                className="hover:text-white transition-colors"
              >
                Investigation
              </button>
              <button
                type="button"
                onClick={() => navigate("/audit")}
                className="hover:text-white transition-colors"
              >
                Audit Chain
              </button>
              <a
                href="https://github.com/MajorUnfazed/rootline"
                target="_blank"
                rel="noreferrer"
                className="hover:text-white transition-colors"
              >
                GitHub
              </a>
            </div>
          </footer>
        </div>
      </section>
    </div>
  );
}
