import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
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
  isSwitchingMode: boolean;
  refreshSystem: () => Promise<void>;
  switchClearingMode: (mode: SwitchMode, reseed?: boolean) => Promise<void>;
  recordUnmaskedResults: (results: UnmaskItemResult[]) => void;
  notify: (text: string, tone?: "success" | "error" | "info") => void;
  toasts: ToastMessage[];
  dismissToast: (id: number) => void;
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
  const [backendOnline, setBackendOnline] = useState<boolean>(true);
  const [isSwitchingMode, setIsSwitchingMode] = useState<boolean>(false);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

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

  const refreshSystem = useCallback(async () => {
    try {
      const [h, verify, branches] = await Promise.all([
        api.getHealth(),
        api.verifyAuditChain(),
        api.getHotBranches(),
      ]);
      setHealth(h);
      setSwitchMode(h.switch_mode);
      setAuditStatus(verify);
      setHotBranches(branches.branches);
      setBackendOnline(true);
    } catch {
      setBackendOnline(false);
    }
  }, []);

  useEffect(() => {
    void refreshSystem();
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
        backendOnline,
        isSwitchingMode,
        refreshSystem,
        switchClearingMode,
        recordUnmaskedResults,
        notify,
        toasts,
        dismissToast,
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
