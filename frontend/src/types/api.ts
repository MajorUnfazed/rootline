export type SwitchMode = "PROVENANCE" | "LEGACY";

export type RiskLevel = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";

export type KeyholderId =
  | "BANK_FRAUD_OFFICER"
  | "REGULATOR_RBI"
  | "CYBERCRIME_IO";

export interface HealthResponse {
  status: string;
  service: string;
  switch_mode: SwitchMode;
  audit_chain_valid: boolean;
  database_stats: {
    bank_accounts: number;
    transaction_edges: number;
  };
}

export interface ScenarioManifest {
  suspect_account_id: string;
  suspect_hash: string;
  anchor_time_ms: number;
  anchor_amount_paise: number;
  utr_ids: Record<string, string>;
  initiation_point_id: string | null;
  initiation_district: string | null;
}

export type ScenariosMap = Record<string, ScenarioManifest>;

export interface ScoreBreakdown {
  time: number;
  amount: number;
  cold_edge: number;
}

export interface ScoredEdge {
  utr_id: string;
  from_hash: string;
  to_hash: string;
  amount_paise: number;
  timestamp_ms: number;
  channel: string;
  origin_bank_id: string;
  provenance_locked: boolean;
  has_provenance_blob?: boolean;
  hop_score: number;
  score_breakdown: ScoreBreakdown;
}

export interface PathVelocity {
  is_rapid_relay: boolean;
  velocity_paise_per_min: number;
  span_minutes: number;
}

export interface ScoredPath {
  path_id: string;
  confidence: number;
  flags: string[];
  edges: ScoredEdge[];
  path_velocity?: PathVelocity;
}

export interface CycleDetection {
  cycle_nodes: string[];
  utr_ids: string[];
  duration_ms: number;
  closing_utr_id: string;
}

export interface ConvergentOrigin {
  origin_hash: string;
  origin_bank_id: string;
  path_ids: string[];
  distinct_intermediaries: string[];
  total_attributed_paise: number;
  attribution_ratio: number;
  combined_confidence: number;
}

export interface FlowAttributionSummary {
  total_attributed_paise: number;
  unexplained_paise: number;
  per_path_attributed_paise: Record<string, number>;
  per_origin_attributed_paise: Record<string, number>;
  bottleneck_utrs: string[];
}

export interface InvestigationMetrics {
  elapsed_ms: number;
  nodes_expanded: number;
  edges_scanned: number;
}

export interface HiddenSibling {
  middleman_hash: string;
  sibling_hash: string;
  utr_id: string;
  amount_paise: number;
  timestamp_ms: number;
  delta_ms: number;
  channel: string;
  origin_bank_id: string;
  cold_edge_score: number;
}

export interface TraceResponse {
  suspect_hash: string;
  anchor_time_ms: number;
  anchor_amount_paise: number;
  paths: ScoredPath[];
  cycles_detected: CycleDetection[];
  stopped_supernodes: string[];
  convergent_origins: ConvergentOrigin[];
  flow_summary: FlowAttributionSummary | null;
  metrics: InvestigationMetrics;
  hidden_siblings: HiddenSibling[];
  mermaid_diagram?: string;
}

export interface CashOutEndpoint {
  utr_id: string;
  from_hash: string;
  to_hash: string;
  channel: string;
  amount_paise: number;
  timestamp_ms: number;
  origin_bank_id: string;
  path_id: string;
}

export interface ForwardTraceResponse {
  source_hash: string;
  anchor_time_ms: number;
  anchor_amount_paise: number;
  paths: ScoredPath[];
  cash_out_endpoints: CashOutEndpoint[];
  cycles_detected: CycleDetection[];
  stopped_supernodes: string[];
  flow_summary: FlowAttributionSummary | null;
  metrics: InvestigationMetrics;
  mermaid_diagram?: string;
}

export interface BridgeTraceResponse {
  source_hash: string;
  target_hash: string;
  start_time_ms: number;
  end_time_ms: number;
  amount_paise: number;
  bridge_paths: ScoredPath[];
  meeting_nodes: string[];
  stopped_supernodes: string[];
  metrics: InvestigationMetrics;
  mermaid_diagram?: string;
}

export interface SharedOrigin {
  origin_hash: string;
  origin_bank_id: string;
  suspect_hashes: string[];
  suspect_count: number;
  combined_attributed_paise: number;
  indicative_volume_paise: number;
  mean_confidence: number;
  path_refs: Array<{ suspect_hash: string; path_id: string }>;
}

export interface SharedRelay {
  relay_hash: string;
  suspect_hashes: string[];
  suspect_count: number;
  total_pass_through_paise: number;
  mean_confidence: number;
}

export interface UnifiedCampaignEdge {
  utr_id: string;
  from_hash: string;
  to_hash: string;
  amount_paise: number;
  timestamp_ms: number;
  channel: string;
  origin_bank_id: string;
  provenance_locked: boolean;
  has_provenance_blob?: boolean;
  suspect_hashes: string[];
  max_hop_score: number;
}

export interface CampaignResponse {
  suspect_hashes: string[];
  shared_origins: SharedOrigin[];
  shared_relays: SharedRelay[];
  unified_edges: UnifiedCampaignEdge[];
  stopped_supernodes: string[];
  campaign_metrics: {
    total_elapsed_ms: number;
    suspects_investigated: number;
    total_unique_nodes: number;
    total_unique_edges: number;
    total_nodes_expanded: number;
    total_edges_scanned: number;
  };
  mermaid_diagram?: string;
}

export interface ApprovalToken {
  approver_id: string;
  signature: string;
  approved_at_ms?: number;
  key_fingerprint?: string;
}

export interface DecryptedProvenance {
  home_branch_code: string;
  branch_district: string;
  initiation_point_id: string;
  initiation_district: string;
  account_age_days: number;
  [key: string]: unknown;
}

export interface UnmaskItemResult {
  utr_id: string;
  status: "UNMASKED" | "STRIPPED_BY_LEGACY_HUB" | "NOT_FOUND";
  from_hash?: string;
  to_hash?: string;
  origin_bank_id?: string;
  amount_paise?: number;
  decrypted_provenance: DecryptedProvenance | null;
  audit_entry_hash?: string;
  audit_record_id?: number;
}

export interface UnmaskResponse {
  status: string;
  case_id: string;
  investigator_id: string;
  verified_approvers: string[];
  results: UnmaskItemResult[];
}

export interface AuditLogEntry {
  id: number;
  timestamp_ms: number;
  actor_id: string;
  action: string;
  target_id: string;
  case_id: string;
  reason: string;
  prev_hash: string;
  entry_hash: string;
}

export interface AuditVerifyResponse {
  chain_valid: boolean;
  total_records: number;
  latest_hash: string;
  tampered_record_id: number | null;
  detail?: string;
}

export interface HotBranch {
  home_branch_code: string;
  origin_bank_id: string;
  branch_district: string;
  flagged_utr_count: number;
  distinct_case_count: number;
  total_flagged_paise: number;
  avg_account_age_days: number;
  district_mismatch_count: number;
  district_mismatch_rate: number;
  risk_score: number;
}

export interface WorkbenchCase {
  case_id: string;
  scenario_key: string | null;
  title: string;
  typology: string;
  risk: RiskLevel;
  exposure_paise: number;
  owner: string;
  status: string;
  sla_minutes: number;
  suspect_hash: string;
  anchor_time_ms: number;
  anchor_amount_paise: number;
  notes: string;
  created_at_ms: number;
}

export interface BreakGlassRequestItem {
  request_id: string;
  case_id: string;
  title: string;
  requested_by: string;
  reason: string;
  utr_ids: string[];
  approvals: ApprovalToken[];
  approval_count: number;
  threshold: number;
  total_keyholders: number;
  status: "PENDING" | "READY" | "RELEASED";
  released_results: UnmaskItemResult[] | null;
  created_at_ms: number;
}

export interface ConsortiumNodeHealth {
  node: string;
  status: "ONLINE" | "DEGRADED";
  last_sync: string;
  latency_ms: number;
  accounts: number;
  transactions: number;
}

export interface WorkbenchOverview {
  kpis: {
    open_cases: number;
    critical_high: number;
    median_trace_ms: number;
    sla_urgent_count: number;
    pending_approvals: number;
  };
  switch_mode: SwitchMode;
  typology_breakdown: Array<{
    typology: string;
    count: number;
    ratio: number;
  }>;
  attention_items: Array<{
    case_id: string;
    title: string;
    subtitle: string;
    badge: string;
    badge_tone: "critical" | "warning" | "info";
    target_route: string;
    scenario_key: string | null;
  }>;
  consortium_nodes: ConsortiumNodeHealth[];
}

export interface TransferIngestResponse {
  status: string;
  switch_mode: SwitchMode;
  utr_id: string;
  from_hash: string;
  to_hash: string;
  amount_paise: number;
  has_provenance_blob: boolean;
  provenance_encrypted: boolean;
}
