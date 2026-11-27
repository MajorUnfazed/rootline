import React, { useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import {
  LayoutGrid,
  Briefcase,
  GitBranch,
  KeyRound,
  ShieldCheck,
  PanelLeft,
  X,
  RefreshCw,
  Compass,
  ArrowLeft,
} from "lucide-react";
import { useWorkbench } from "../../context/WorkbenchContext";
import { AuditChainPill } from "../ui/Badges";

const NAV_ITEMS = [
  { to: "/app", label: "Command Center", icon: LayoutGrid, exact: true },
  { to: "/cases", label: "Cases", icon: Briefcase, exact: false },
  { to: "/investigation", label: "Investigation", icon: GitBranch, exact: false },
  { to: "/approvals", label: "Approvals", icon: KeyRound, exact: false },
  { to: "/audit", label: "Audit & Access", icon: ShieldCheck, exact: false },
];

const ROUTE_TITLES: Record<string, string> = {
  "/app": "Command Center",
  "/cases": "Cases",
  "/investigation": "Investigation Workspace",
  "/approvals": "Break-Glass Approvals",
  "/audit": "Audit & Access",
};

export function AppShell({
  children,
  topSlot,
}: {
  children: React.ReactNode;
  topSlot?: React.ReactNode;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const {
    auditStatus,
    switchMode,
    officerId,
    officerTier,
    backendStatus,
    isSwitchingMode,
    refreshSystem,
    switchClearingMode,
    toasts,
    dismissToast,
    tourStep,
    startTour,
  } = useWorkbench();

  const isInvestigation = location.pathname.startsWith("/investigation");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [modeMenuOpen, setModeMenuOpen] = useState(false);
  const [retrying, setRetrying] = useState(false);

  const pageTitle = ROUTE_TITLES[location.pathname] ?? "Zescue Enterprise";
  const chainValid = auditStatus ? auditStatus.chain_valid : true;
  const isLocalHost =
    typeof window !== "undefined" &&
    (window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1");

  async function handleRetryConnection() {
    setRetrying(true);
    await refreshSystem();
    setRetrying(false);
  }

  function handleLaunchTour() {
    startTour(1);
    navigate("/investigation?case=CASE-2041&tour=1");
  }

  return (
    <div className="min-h-screen flex bg-[#F8FAFC] text-[#0F172A]">
      {/* Dark Navy Sidebar — fixed on standard views, slide-over drawer on Investigation */}
      {!isInvestigation && (
        <aside className="w-[220px] shrink-0 bg-[#0F1422] text-slate-300 flex flex-col justify-between select-none">
          <div>
            <div className="px-5 pt-6 pb-5">
              <button
                type="button"
                onClick={() => navigate("/")}
                className="inline-flex items-center gap-2.5 text-left text-[15px] font-bold tracking-[0.06em] text-white uppercase cursor-pointer"
                title="Back to Zescue homepage"
              >
                <img
                  src="/logo.jpg"
                  alt="Zescue"
                  className="h-7 w-7 rounded object-cover"
                />
                <span>ZESCUE</span>
              </button>
            </div>
            <nav className="px-3 space-y-1">
              {NAV_ITEMS.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.exact}
                  className={({ isActive }) =>
                    `flex items-center gap-2.5 rounded-lg px-3.5 py-2.5 text-[13.5px] font-medium transition-colors ${
                      isActive
                        ? "bg-[#5B4FE9] text-white shadow-sm"
                        : "text-slate-300 hover:bg-white/5 hover:text-white"
                    }`
                  }
                >
                  {item.label}
                </NavLink>
              ))}
            </nav>
          </div>
          <div className="px-4 py-4 border-t border-white/5 space-y-3">
            <button
              type="button"
              onClick={() => navigate("/")}
              className="w-full inline-flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-slate-400 hover:bg-white/5 hover:text-white transition-colors"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Product Overview
            </button>
            <div className="px-1 text-[11px] leading-relaxed text-slate-400">
              <div>v4.2 · Tenant: BANK_A</div>
              <div>Region: India (on-prem)</div>
            </div>
          </div>
        </aside>
      )}

      {/* Slide-over drawer when triggered from Investigation Workspace */}
      {isInvestigation && drawerOpen && (
        <div className="fixed inset-0 z-50 flex">
          <div
            className="fixed inset-0 bg-slate-900/40 backdrop-blur-[1px]"
            onClick={() => setDrawerOpen(false)}
          />
          <aside className="relative z-10 w-[230px] bg-[#0F1422] text-slate-300 flex flex-col justify-between shadow-2xl">
            <div>
              <div className="px-5 pt-5 pb-4 flex items-center justify-between">
                <button
                  type="button"
                  onClick={() => {
                    setDrawerOpen(false);
                    navigate("/");
                  }}
                  className="inline-flex items-center gap-2.5 text-[15px] font-bold tracking-[0.06em] text-white uppercase cursor-pointer"
                  title="Back to Zescue homepage"
                >
                  <img
                    src="/logo.jpg"
                    alt="Zescue"
                    className="h-7 w-7 rounded object-cover"
                  />
                  <span>ZESCUE</span>
                </button>
                <button
                  type="button"
                  onClick={() => setDrawerOpen(false)}
                  className="rounded-md p-1 text-slate-400 hover:bg-white/10 hover:text-white"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <nav className="px-3 space-y-1">
                {NAV_ITEMS.map((item) => {
                  const Icon = item.icon;
                  return (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      end={item.exact}
                      onClick={() => setDrawerOpen(false)}
                      className={({ isActive }) =>
                        `flex items-center gap-2.5 rounded-lg px-3.5 py-2.5 text-[13.5px] font-medium transition-colors ${
                          isActive
                            ? "bg-[#5B4FE9] text-white"
                            : "text-slate-300 hover:bg-white/5 hover:text-white"
                        }`
                      }
                    >
                      <Icon className="h-4 w-4 opacity-80" />
                      {item.label}
                    </NavLink>
                  );
                })}
              </nav>
            </div>
            <div className="px-4 py-4 border-t border-white/5 space-y-3">
              <button
                type="button"
                onClick={() => {
                  setDrawerOpen(false);
                  navigate("/");
                }}
                className="w-full inline-flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-slate-400 hover:bg-white/5 hover:text-white transition-colors"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                Product Overview
              </button>
              <div className="px-1 text-[11px] leading-relaxed text-slate-400">
                <div>v4.2 · Tenant: BANK_A</div>
                <div>Region: India (on-prem)</div>
              </div>
            </div>
          </aside>
        </div>
      )}

      {/* Main Column */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Top Bar */}
        <header className="h-[60px] shrink-0 bg-white border-b border-slate-200 px-6 flex items-center justify-between gap-4 no-print">
          {isInvestigation ? (
            <div className="flex items-center gap-3 min-w-0">
              <button
                type="button"
                onClick={() => setDrawerOpen(true)}
                className="inline-flex items-center gap-2.5 rounded-lg py-1 pr-2 hover:bg-slate-50 transition"
                title="Open Zescue navigation menu"
              >
                <span className="h-7 w-7 rounded-md bg-[#5B4FE9] flex items-center justify-center text-white shadow-xs">
                  <PanelLeft className="h-4 w-4" />
                </span>
                <span className="text-[14px] font-bold tracking-[0.04em] text-[#0F172A] uppercase whitespace-nowrap">
                  ZESCUE ENTERPRISE
                </span>
              </button>

              <span className="hidden lg:inline-flex items-center rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-[11.5px] font-medium text-slate-600 whitespace-nowrap">
                BANK_A / BANK_B / BANK_C
              </span>

              {/* Interactive Provenance / Legacy Mode Switcher */}
              <div className="relative">
                <button
                  type="button"
                  disabled={isSwitchingMode}
                  onClick={() => setModeMenuOpen((v) => !v)}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11.5px] font-semibold tracking-wide transition whitespace-nowrap ${
                    switchMode === "PROVENANCE"
                      ? "border-[#C7D2FE] bg-[#EEF2FF] text-[#4338CA] hover:bg-[#E0E7FF]"
                      : "border-[#FDE68A] bg-[#FEF3C7] text-[#B45309] hover:bg-[#FDE68A]/70"
                  } ${
                    tourStep === 2
                      ? "ring-2 ring-[#5B4FE9] ring-offset-2"
                      : ""
                  }`}
                >
                  {isSwitchingMode && (
                    <RefreshCw className="h-3 w-3 animate-spin" />
                  )}
                  {switchMode === "PROVENANCE"
                    ? "PROVENANCE MODE · ACTIVE"
                    : "LEGACY MODE · STRIPPED"}
                </button>
                {modeMenuOpen && (
                  <>
                    <div
                      className="fixed inset-0 z-30"
                      onClick={() => setModeMenuOpen(false)}
                    />
                    <div className="absolute left-0 mt-2 z-40 w-72 rounded-xl border border-slate-200 bg-white p-2 shadow-lg">
                      <div className="px-2.5 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                        ClearingSwitch Provenance Mode
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          setModeMenuOpen(false);
                          void switchClearingMode("PROVENANCE", false);
                        }}
                        className="w-full text-left rounded-lg px-2.5 py-2 text-xs hover:bg-slate-50"
                      >
                        <div className="font-semibold text-[#4338CA]">
                          PROVENANCE Mode (AES-256-GCM)
                        </div>
                        <div className="text-slate-500 mt-0.5">
                          Encrypts origin branch &amp; initiation metadata on new transfers
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setModeMenuOpen(false);
                          void switchClearingMode("LEGACY", false);
                        }}
                        className="w-full text-left rounded-lg px-2.5 py-2 text-xs hover:bg-slate-50"
                      >
                        <div className="font-semibold text-[#B45309]">
                          LEGACY Mode (Hub Strips Metadata)
                        </div>
                        <div className="text-slate-500 mt-0.5">
                          Simulates legacy clearing hub stripping provenance on new transfers
                        </div>
                      </button>
                      <div className="my-1 border-t border-slate-100" />
                      <button
                        type="button"
                        onClick={() => {
                          setModeMenuOpen(false);
                          void switchClearingMode(
                            switchMode === "PROVENANCE" ? "LEGACY" : "PROVENANCE",
                            true
                          );
                        }}
                        className="w-full text-left rounded-lg px-2.5 py-2 text-xs hover:bg-slate-50"
                      >
                        <div className="font-semibold text-slate-800">
                          Reseed Demo DB in{" "}
                          {switchMode === "PROVENANCE" ? "LEGACY" : "PROVENANCE"} Mode
                        </div>
                        <div className="text-slate-500 mt-0.5">
                          Rebuilds all 15,675 edges to compare encrypted vs stripped unmasking
                        </div>
                      </button>
                    </div>
                  </>
                )}
              </div>
            </div>
          ) : (
            <h1 className="text-[19px] font-bold tracking-tight text-[#0F172A]">
              {pageTitle}
            </h1>
          )}

          {/* Right Header Pills */}
          <div className="flex items-center gap-2.5 shrink-0">
            <button
              type="button"
              onClick={handleLaunchTour}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11.5px] font-semibold transition whitespace-nowrap ${
                tourStep !== null
                  ? "border-[#5B4FE9] bg-[#5B4FE9] text-white"
                  : "border-[#C7D2FE] bg-[#EEF2FF] text-[#4338CA] hover:bg-[#E0E7FF]"
              }`}
              title="Walk through how Zescue works in 4 live steps"
            >
              <Compass className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">
                {tourStep !== null ? `Tour ${tourStep}/4` : "Guided Tour"}
              </span>
            </button>
            {!isInvestigation && (
              <span className="hidden md:inline-flex items-center rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-[11.5px] font-medium text-slate-600">
                BANK_A / BANK_B / BANK_C
              </span>
            )}
            <AuditChainPill
              valid={chainValid}
              verbose={isInvestigation}
              onClick={() => navigate("/audit")}
            />
            <span className="hidden sm:inline-flex items-center rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-[11.5px] font-medium text-slate-700">
              {officerId} · {officerTier}
            </span>
          </div>
        </header>

        {/* Guided Demo Tour Slot */}
        {topSlot}

        {/* Cold-start Connecting Banner */}
        {backendStatus === "connecting" && (
          <div className="bg-[#EEF2FF] border-b border-[#C7D2FE] px-6 py-2 text-xs text-[#3730A3] flex items-center gap-2 no-print">
            <RefreshCw className="h-3.5 w-3.5 animate-spin shrink-0" />
            <span>
              Warming up live 3-bank consortium ledger (BANK_A / BANK_B / BANK_C)…
            </span>
          </div>
        )}

        {/* Backend Offline Warning (Production-safe) */}
        {backendStatus === "offline" && (
          <div className="bg-amber-50 border-b border-amber-200 px-6 py-2 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2 no-print">
            <span>
              Live consortium API is temporarily unreachable.{" "}
              {isLocalHost && (
                <>
                  Start FastAPI locally with{" "}
                  <code className="font-mono">
                    uvicorn Backend.main:app --reload
                  </code>
                  .
                </>
              )}
            </span>
            <button
              type="button"
              disabled={retrying}
              onClick={() => void handleRetryConnection()}
              className="inline-flex items-center gap-1.5 rounded-md border border-amber-300 bg-white px-2.5 py-1 text-[11.5px] font-semibold text-amber-900 hover:bg-amber-100/60 transition"
            >
              <RefreshCw
                className={`h-3 w-3 ${retrying ? "animate-spin" : ""}`}
              />
              {retrying ? "Retrying…" : "Retry connection"}
            </button>
          </div>
        )}

        {/* Main View */}
        <main className="flex-1 min-w-0">{children}</main>
      </div>

      {/* Global Toast Stack */}
      {toasts.length > 0 && (
        <div className="fixed bottom-5 left-1/2 -translate-x-1/2 z-50 flex flex-col gap-2 max-w-md no-print">
          {toasts.map((t) => (
            <div
              key={t.id}
              className={`flex items-center justify-between gap-3 rounded-xl border px-4 py-3 text-xs font-medium shadow-lg ${
                t.tone === "success"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                  : t.tone === "error"
                  ? "border-red-200 bg-red-50 text-red-900"
                  : "border-indigo-200 bg-white text-slate-800"
              }`}
            >
              <span>{t.text}</span>
              <button
                type="button"
                onClick={() => dismissToast(t.id)}
                className="text-slate-400 hover:text-slate-700"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
