import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { api } from "../api/client";
import type {
  AuditVerifyResponse,
  HealthResponse,
  HotBranch,
  SwitchMode,
  UnmaskItemResult,
} from "../types/api";

export type BackendStatus = "connecting" | "online" | "offline";

export interface ToastMessage {
  id: number;
  text: string;
  tone: "success" | "error" | "info";
}

interface WorkbenchContextValue {
  health: HealthResponse | null;
  auditStatus: AuditVerifyResponse | null;
  switchMode: SwitchMode;
  hotBranches: HotBranch[];
  unmaskedByUtr: Record<string, UnmaskItemResult>;
  officerId: string;
  officerTier: string;
  backendOnline: boolean;
  backendStatus: BackendStatus;
  isSwitchingMode: boolean;
  refreshSystem: () => Promise<boolean>;
  switchClearingMode: (mode: SwitchMode, reseed?: boolean) => Promise<void>;
  recordUnmaskedResults: (results: UnmaskItemResult[]) => void;
  notify: (text: string, tone?: "success" | "error" | "info") => void;
  toasts: ToastMessage[];
  dismissToast: (id: number) => void;
  tourStep: number | null;
  startTour: (step?: number) => void;
  setTourStep: (step: number | null) => void;
  endTour: () => void;
}

const TOUR_STORAGE_KEY = "zescue_guided_tour_step";

function readInitialTourStep(): number | null {
  try {
    const raw = window.sessionStorage.getItem(TOUR_STORAGE_KEY);
    if (!raw) return null;
    const parsed = Number(raw);
    return parsed >= 1 && parsed <= 4 ? parsed : null;
  } catch {
    return null;
  }
}

const WorkbenchContext = createContext<WorkbenchContextValue | null>(null);

export function WorkbenchProvider({ children }: { children: React.ReactNode }) {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [auditStatus, setAuditStatus] = useState<AuditVerifyResponse | null>(
    null
  );
  const [switchMode, setSwitchMode] = useState<SwitchMode>("PROVENANCE");
  const [hotBranches, setHotBranches] = useState<HotBranch[]>([]);
  const [unmaskedByUtr, setUnmaskedByUtr] = useState<
    Record<string, UnmaskItemResult>
  >({});
  const [backendStatus, setBackendStatus] =
    useState<BackendStatus>("connecting");
  const [isSwitchingMode, setIsSwitchingMode] = useState<boolean>(false);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [tourStep, setTourStepState] = useState<number | null>(() =>
    readInitialTourStep()
  );
  const mountedRef = useRef(true);

  const setTourStep = useCallback((step: number | null) => {
    setTourStepState(step);
    try {
      if (step === null) {
        window.sessionStorage.removeItem(TOUR_STORAGE_KEY);
      } else {
        window.sessionStorage.setItem(TOUR_STORAGE_KEY, String(step));
      }
    } catch {
      // ignore storage restrictions
    }
  }, []);

  const startTour = useCallback(
    (step = 1) => {
      setTourStep(step);
    },
    [setTourStep]
  );

  const endTour = useCallback(() => {
    setTourStep(null);
  }, [setTourStep]);

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const notify = useCallback(
    (text: string, tone: "success" | "error" | "info" = "info") => {
      const id = Date.now() + Math.floor(Math.random() * 1000);
      setToasts((prev) => [...prev.slice(-3), { id, text, tone }]);
      window.setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
      }, 4500);
    },
    []
  );

  const refreshSystem = useCallback(async (): Promise<boolean> => {
    try {
      const [h, verify, branches] = await Promise.all([
        api.getHealth(),
        api.verifyAuditChain(),
        api.getHotBranches(),
      ]);
      if (!mountedRef.current) return true;
      setHealth(h);
      setSwitchMode(h.switch_mode);
      setAuditStatus(verify);
      setHotBranches(branches.branches);
      setBackendStatus("online");
      return true;
    } catch {
      return false;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    let cancelled = false;

    async function bootstrapWithRetry() {
      setBackendStatus("connecting");
      const maxAttempts = 4;
      for (let attempt = 0; attempt < maxAttempts; attempt++) {
        if (cancelled) return;
        const ok = await refreshSystem();
        if (ok) return;
        if (attempt < maxAttempts - 1) {
          await new Promise((resolve) => window.setTimeout(resolve, 1500));
        }
      }
      if (!cancelled) {
        setBackendStatus("offline");
      }
    }

    void bootstrapWithRetry();
    return () => {
      cancelled = true;
      mountedRef.current = false;
    };
  }, [refreshSystem]);

  const recordUnmaskedResults = useCallback((results: UnmaskItemResult[]) => {
    setUnmaskedByUtr((prev) => {
      const next = { ...prev };
      for (const item of results) {
        next[item.utr_id] = item;
      }
      return next;
    });
  }, []);

  const switchClearingMode = useCallback(
    async (mode: SwitchMode, reseed = false) => {
      setIsSwitchingMode(true);
      try {
        if (reseed) {
          await api.resetDemo(mode);
          setUnmaskedByUtr({});
          notify(
            `Consortium database reseeded in ${mode} mode`,
            mode === "PROVENANCE" ? "success" : "info"
          );
        } else {
          await api.setSwitchMode(mode);
          notify(
            `ClearingSwitch updated to ${mode} mode (logged to SHA-256 audit chain)`,
            "info"
          );
        }
        await refreshSystem();
      } catch (err) {
        notify(
          err instanceof Error ? err.message : "Failed to switch mode",
          "error"
        );
      } finally {
        setIsSwitchingMode(false);
      }
    },
    [notify, refreshSystem]
  );

  return (
    <WorkbenchContext.Provider
      value={{
        health,
        auditStatus,
        switchMode,
        hotBranches,
        unmaskedByUtr,
        officerId: "OFFICER_07",
        officerTier: "FIU-IND Tier 1",
        backendOnline: backendStatus !== "offline",
        backendStatus,
        isSwitchingMode,
        refreshSystem,
        switchClearingMode,
        recordUnmaskedResults,
        notify,
        toasts,
        dismissToast,
        tourStep,
        startTour,
        setTourStep,
        endTour,
      }}
    >
      {children}
    </WorkbenchContext.Provider>
  );
}

export function useWorkbench(): WorkbenchContextValue {
  const ctx = useContext(WorkbenchContext);
  if (!ctx) {
    throw new Error("useWorkbench must be used inside WorkbenchProvider");
  }
  return ctx;
}
