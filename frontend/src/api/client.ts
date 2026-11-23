import type {
  ApprovalToken,
  AuditLogEntry,
  AuditVerifyResponse,
  BreakGlassRequestItem,
  BridgeTraceResponse,
  CampaignResponse,
  ForwardTraceResponse,
  HealthResponse,
  HotBranch,
  ScenariosMap,
  SwitchMode,
  TraceResponse,
  TransferIngestResponse,
  UnmaskResponse,
  WorkbenchCase,
  WorkbenchOverview,
} from "../types/api";

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });

  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        detail = body.detail;
      } else if (body.detail) {
        detail = JSON.stringify(body.detail);
      }
    } catch {
      // keep default status text
    }
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const api = {
  // Health & Mode
  getHealth: () => requestJson<HealthResponse>("/health"),

  getScenarios: () => requestJson<ScenariosMap>("/api/v1/demo/scenarios"),

  resetDemo: (mode: SwitchMode, seed = 42) =>
    requestJson<{ status: string; mode: SwitchMode; scenarios: string[] }>(
      "/api/v1/demo/reset",
      {
        method: "POST",
        body: JSON.stringify({ mode, seed }),
      }
    ),

  setSwitchMode: (mode: SwitchMode) =>
    requestJson<{ mode: SwitchMode; status: string; audit_entry_hash: string }>(
      "/api/v1/switch/mode",
      {
        method: "POST",
        body: JSON.stringify({ mode }),
      }
    ),

  ingestTransfer: (payload: {
    utr_id: string;
    from_account_id: string;
    to_account_id: string;
    amount_paise: number;
    timestamp_ms: number;
    channel: string;
    initiation_point_id: string;
  }) =>
    requestJson<TransferIngestResponse>("/api/v1/switch/transfer", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Graph Engine Traces
  traceReverse: (payload: {
    suspect_hash: string;
    anchor_time_ms: number;
    anchor_amount_paise: number;
    max_depth?: number;
    sibling_window_ms?: number;
  }) =>
    requestJson<TraceResponse>("/api/v1/trace", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  traceForward: (payload: {
    source_hash: string;
    anchor_time_ms: number;
    anchor_amount_paise: number;
    max_depth?: number;
  }) =>
    requestJson<ForwardTraceResponse>("/api/v1/trace/forward", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  traceBridge: (payload: {
    source_hash: string;
    target_hash: string;
    start_time_ms: number;
    end_time_ms: number;
    amount_paise: number;
    max_depth?: number;
  }) =>
    requestJson<BridgeTraceResponse>("/api/v1/trace/bridge", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  investigateCampaign: (payload: {
    anchors: Array<{
      suspect_hash: string;
      anchor_time_ms: number;
      anchor_amount_paise: number;
      max_depth?: number;
    }>;
    min_shared_suspects?: number;
  }) =>
    requestJson<CampaignResponse>("/api/v1/campaign/investigate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Break-Glass Unmask & Direct Minting
  mintApprovals: (payload: {
    case_id: string;
    utr_ids: string[];
    approver_ids: string[];
  }) =>
    requestJson<{
      case_id: string;
      utr_ids: string[];
      approvals: ApprovalToken[];
    }>("/api/v1/demo/approvals", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  unmask: (payload: {
    utr_ids: string[];
    investigator_id: string;
    case_id: string;
    reason: string;
    approvals: ApprovalToken[];
  }) =>
    requestJson<UnmaskResponse>("/api/v1/unmask", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Audit & Hot Branches
  getAuditLogs: (limit = 100, caseId?: string) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (caseId) params.set("case_id", caseId);
    return requestJson<{ count: number; entries: AuditLogEntry[] }>(
      `/api/v1/audit/logs?${params.toString()}`
    );
  },

  verifyAuditChain: () =>
    requestJson<AuditVerifyResponse>("/api/v1/audit/verify"),

  getHotBranches: () =>
    requestJson<{ count: number; branches: HotBranch[] }>(
      "/api/v1/analytics/branches"
    ),

  // Workbench Persistence (Cases, Approval Queue, Overview)
  getOverview: () =>
    requestJson<WorkbenchOverview>("/api/v1/workbench/overview"),

  listCases: (filters?: {
    search?: string;
    risk?: string;
    typology?: string;
    owner?: string;
  }) => {
    const params = new URLSearchParams();
    if (filters?.search) params.set("search", filters.search);
    if (filters?.risk && filters.risk !== "All")
      params.set("risk", filters.risk);
    if (filters?.typology && filters.typology !== "All")
      params.set("typology", filters.typology);
    if (filters?.owner && filters.owner !== "All")
      params.set("owner", filters.owner);
    const qs = params.toString();
    return requestJson<{ count: number; cases: WorkbenchCase[] }>(
      `/api/v1/cases${qs ? `?${qs}` : ""}`
    );
  },

  createCase: (payload: {
    title: string;
    typology: string;
    risk: string;
    exposure_paise: number;
    owner: string;
    suspect_hash: string;
    anchor_time_ms: number;
    notes?: string;
  }) =>
    requestJson<WorkbenchCase>("/api/v1/cases", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateCase: (
    caseId: string,
    payload: { owner?: string; status?: string; risk?: string; notes?: string }
  ) =>
    requestJson<WorkbenchCase>(`/api/v1/cases/${encodeURIComponent(caseId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  listApprovalRequests: () =>
    requestJson<{
      count: number;
      valid_keyholders: string[];
      requests: BreakGlassRequestItem[];
    }>("/api/v1/approvals/requests"),

  createApprovalRequest: (payload: {
    case_id: string;
    title: string;
    requested_by: string;
    reason: string;
    utr_ids: string[];
  }) =>
    requestJson<BreakGlassRequestItem>("/api/v1/approvals/requests", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  approveRequest: (requestId: string, approverId: string) =>
    requestJson<BreakGlassRequestItem>(
      `/api/v1/approvals/requests/${encodeURIComponent(requestId)}/approve`,
      {
        method: "POST",
        body: JSON.stringify({ approver_id: approverId }),
      }
    ),

  releaseRequest: (requestId: string, investigatorId = "OFFICER_07") =>
    requestJson<{
      request: BreakGlassRequestItem;
      verified_approvers: string[];
      results: UnmaskResponse["results"];
    }>(`/api/v1/approvals/requests/${encodeURIComponent(requestId)}/release`, {
      method: "POST",
      body: JSON.stringify({ investigator_id: investigatorId }),
    }),
};
