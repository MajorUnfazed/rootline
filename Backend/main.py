from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, model_validator

from Backend.analytics import (
    UnmaskedBranchStore,
    compute_path_velocity,
    find_hidden_siblings,
)
from Backend.audit_log import AUDIT_PRAGMAS, HashChainedAuditLog
from Backend.crypto_vault import (
    STRIPPED_BY_LEGACY_HUB,
    ApprovalAuthorizationError,
    ApprovalRegistry,
    HeadwaterProvenanceCrypto,
    ProvenanceTamperError,
)
from Backend.workbench import WorkbenchStore, create_workbench_router
from graph_engine.campaign import investigate_campaign
from graph_engine.export import to_mermaid
from graph_engine.forward import trace_between, trace_forward
from graph_engine.models import ForwardTraceConfig, InvestigationConfig
from graph_engine.repository import SQLiteGraphRepository
from graph_engine.traversal import investigate
from simulator.bank_store import BankStore
from simulator.seeder import SeedManifest, seed_demo_database
from simulator.switch import ClearingSwitch

DEFAULT_DB_PATH = (
    Path(tempfile.gettempdir())
    if os.getenv("VERCEL") == "1" and os.getenv("VERCEL_ENV") != "development"
    else ROOT_DIR / ".cache_data"
) / "headwater_aml.db"

_DEMO_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS demo_metadata (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""


# =====================================================================
# PYDANTIC V2 REQUEST SCHEMAS (ZERO DEPRECATION WARNINGS)
# =====================================================================
class TraceRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    suspect_hash: str = Field(..., min_length=1, description="Account hash of the suspect")
    anchor_time_ms: int = Field(default=1_795_332_000_000, ge=0)
    anchor_amount_paise: int = Field(
        ..., gt=0, json_schema_extra={"example": 10_000_000}
    )
    max_depth: int = Field(default=5, ge=1, le=10)
    sibling_window_ms: int = Field(default=30 * 60 * 1000, ge=1)


class ForwardTraceRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    source_hash: str = Field(..., min_length=1)
    anchor_time_ms: int = Field(default=1_795_332_000_000, ge=0)
    anchor_amount_paise: int = Field(
        ..., gt=0, json_schema_extra={"example": 10_000_000}
    )
    max_depth: int = Field(default=5, ge=1, le=10)


class BridgeTraceRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    source_hash: str = Field(..., min_length=1)
    target_hash: str = Field(..., min_length=1)
    start_time_ms: int = Field(default=1_795_330_000_000, ge=0)
    end_time_ms: int = Field(default=1_795_332_000_000, ge=0)
    amount_paise: int = Field(..., gt=0, json_schema_extra={"example": 10_000_000})
    max_depth: int = Field(default=6, ge=1, le=10)

    @model_validator(mode="after")
    def _validate_time_window(self) -> BridgeTraceRequest:
        if self.start_time_ms > self.end_time_ms:
            raise ValueError("start_time_ms must be <= end_time_ms")
        return self


class CampaignRequest(BaseModel):
    anchors: list[TraceRequest] = Field(..., min_length=1)
    min_shared_suspects: int = Field(default=2, ge=1)


class TransferIngestRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    utr_id: str = Field(..., min_length=1, json_schema_extra={"example": "UTR-LIVE-9001"})
    from_account_id: str = Field(
        ..., min_length=1, json_schema_extra={"example": "BANKA-ACC-000001"}
    )
    to_account_id: str = Field(
        ..., min_length=1, json_schema_extra={"example": "BANKB-ACC-000002"}
    )
    amount_paise: int = Field(..., gt=0, json_schema_extra={"example": 250_000})
    timestamp_ms: int = Field(default=1_795_332_060_000, ge=0)
    channel: str = Field(
        default="IMPS", min_length=1, json_schema_extra={"example": "IMPS"}
    )
    initiation_point_id: str = Field(
        default="IMPS-CHN-901",
        min_length=1,
        json_schema_extra={"example": "IMPS-CHN-901"},
    )


class ApprovalToken(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    approver_id: str = Field(..., min_length=1)
    signature: str = Field(..., min_length=1)


class UnmaskRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    utr_ids: list[str] = Field(default_factory=list)
    utr_id: str | None = Field(default=None)
    investigator_id: str = Field(
        ..., min_length=1, json_schema_extra={"example": "OFFICER_07"}
    )
    case_id: str = Field(
        ..., min_length=1, json_schema_extra={"example": "CASE-2026-104"}
    )
    reason: str = Field(
        ...,
        min_length=5,
        json_schema_extra={"example": "2-of-3 court-authorized AML trace"},
    )
    approvals: list[ApprovalToken] = Field(default_factory=list)

    @model_validator(mode="after")
    def _normalize_utrs(self) -> UnmaskRequest:
        combined: list[str] = []
        if self.utr_id:
            combined.append(self.utr_id)
        for u in self.utr_ids:
            if u and u not in combined:
                combined.append(u)
        if not combined:
            raise ValueError("Provide at least one UTR in utr_ids or utr_id")
        self.utr_ids = combined
        return self


class DemoApprovalMintRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    case_id: str = Field(
        ..., min_length=1, json_schema_extra={"example": "CASE-2026-104"}
    )
    utr_ids: list[str] = Field(
        ..., min_length=1, json_schema_extra={"example": ["UTR-MR-HOP-1"]}
    )
    approver_ids: list[str] = Field(
        default=["BANK_FRAUD_OFFICER", "REGULATOR_RBI"],
        min_length=1,
    )


class DemoResetRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    mode: str = Field(
        default="PROVENANCE", json_schema_extra={"example": "PROVENANCE"}
    )
    seed: int = Field(default=42)


class SwitchModeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    mode: str = Field(
        ..., min_length=1, json_schema_extra={"example": "PROVENANCE"}
    )


# =====================================================================
# HELPERS
# =====================================================================
def _serialize_manifest(manifest: SeedManifest) -> dict[str, Any]:
    return {
        name: {
            "suspect_account_id": m.suspect_account_id,
            "suspect_hash": m.suspect_hash,
            "anchor_time_ms": m.anchor_time_ms,
            "anchor_amount_paise": m.anchor_amount_paise,
            "utr_ids": dict(m.utr_ids),
            "initiation_point_id": m.initiation_point_id,
            "initiation_district": m.initiation_district,
        }
        for name, m in manifest.scenarios.items()
    }


def _save_scenarios_metadata(
    conn: sqlite3.Connection, scenarios: dict[str, Any]
) -> None:
    conn.executescript(_DEMO_META_SCHEMA)
    with conn:
        conn.execute(
            """
            INSERT INTO demo_metadata (key, value_json)
            VALUES ('scenarios', ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
            """,
            (json.dumps(scenarios, sort_keys=True),),
        )


def _load_scenarios_metadata(conn: sqlite3.Connection) -> dict[str, Any]:
    conn.executescript(_DEMO_META_SCHEMA)
    row = conn.execute(
        "SELECT value_json FROM demo_metadata WHERE key = 'scenarios'"
    ).fetchone()
    if row is None:
        return {}
    return json.loads(row[0])


def _collect_utr_ids(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        utr = node.get("utr_id")
        if isinstance(utr, str) and utr:
            out.add(utr)
        for val in node.values():
            _collect_utr_ids(val, out)
    elif isinstance(node, list):
        for item in node:
            _collect_utr_ids(item, out)


def _patch_edges_recursive(node: Any, blob_lengths: dict[str, int]) -> None:
    if isinstance(node, dict):
        utr = node.get("utr_id")
        if isinstance(utr, str) and utr in blob_lengths:
            has_blob = blob_lengths[utr] > 0
            node["has_provenance_blob"] = has_blob
            node["provenance_locked"] = has_blob
        for val in node.values():
            _patch_edges_recursive(val, blob_lengths)
    elif isinstance(node, list):
        for item in node:
            _patch_edges_recursive(item, blob_lengths)


def _enrich_edges_with_provenance_flags(
    conn: sqlite3.Connection,
    lock: threading.RLock,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Attach accurate has_provenance_blob & provenance_locked booleans to all edges."""
    utr_ids: set[str] = set()
    _collect_utr_ids(payload, utr_ids)
    if not utr_ids:
        return payload

    blob_lengths: dict[str, int] = {}
    ordered = sorted(utr_ids)
    with lock:
        for start in range(0, len(ordered), 500):
            chunk = ordered[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT utr_id, length(encrypted_provenance) "
                f"FROM transaction_edges WHERE utr_id IN ({placeholders})",
                chunk,
            ).fetchall()
            for utr_id, length in rows:
                blob_lengths[utr_id] = int(length or 0)

    _patch_edges_recursive(payload, blob_lengths)
    return payload


def _bootstrap_runtime(
    application: FastAPI,
    db_path: Path,
    mode: str,
    crypto: HeadwaterProvenanceCrypto,
    seed: int = 42,
    force_reseed: bool = False,
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    need_seed = force_reseed or (not db_path.exists()) or db_path.stat().st_size == 0

    scenarios_dict: dict[str, Any] = {}
    manifest: SeedManifest | None = None
    if need_seed:
        manifest = seed_demo_database(
            db_path, crypto=crypto, mode=mode, seed=seed
        )
        scenarios_dict = _serialize_manifest(manifest)

    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.executescript(AUDIT_PRAGMAS)
    lock = threading.RLock()
    repo = SQLiteGraphRepository(connection=conn, init_schema=True)
    bank_store = BankStore(connection=conn)
    switch = ClearingSwitch(
        repo=repo,
        bank_store=bank_store,
        crypto=crypto,
        supernode_threshold=500,
        mode=mode,
    )
    audit_log = HashChainedAuditLog(connection=conn, lock=lock)
    branch_store = UnmaskedBranchStore(connection=conn, lock=lock)

    if need_seed:
        _save_scenarios_metadata(conn, scenarios_dict)
    else:
        scenarios_dict = _load_scenarios_metadata(conn)

    approvals_registry = ApprovalRegistry()
    workbench_store = WorkbenchStore(
        connection=conn,
        lock=lock,
        scenarios=scenarios_dict,
        approvals=approvals_registry,
    )

    application.state.db_path = db_path
    application.state.conn = conn
    application.state.db_lock = lock
    application.state.repo = repo
    application.state.bank_store = bank_store
    application.state.switch = switch
    application.state.audit_log = audit_log
    application.state.branch_store = branch_store
    application.state.crypto = crypto
    application.state.approvals = approvals_registry
    application.state.workbench = workbench_store
    application.state.trace_latencies_ms = []
    application.state.manifest = manifest
    application.state.scenarios = scenarios_dict


# =====================================================================
# APPLICATION FACTORY
# =====================================================================
def create_app(
    db_path: str | Path | None = None,
    mode: str = "PROVENANCE",
    crypto: HeadwaterProvenanceCrypto | None = None,
) -> FastAPI:
    resolved_db = Path(
        db_path
        if db_path is not None
        else os.getenv("HEADWATER_DB_PATH", str(DEFAULT_DB_PATH))
    )
    resolved_crypto = crypto if crypto is not None else HeadwaterProvenanceCrypto()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        _bootstrap_runtime(
            application,
            db_path=resolved_db,
            mode=mode,
            crypto=resolved_crypto,
            force_reseed=False,
        )
        yield
        conn: sqlite3.Connection | None = getattr(application.state, "conn", None)
        if conn is not None:
            conn.close()

    application = FastAPI(
        title="Headwater AML Provenance & Intelligence API",
        description="Privacy-Preserving 3-Bank Provenance, Temporal Graph & Break-Glass Audit API",
        version="1.0.0",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/")
    @application.get("/health")
    def health_check(request: Request):
        st = request.app.state
        with st.db_lock:
            tx_count = st.conn.execute(
                "SELECT COUNT(*) FROM transaction_edges"
            ).fetchone()[0]
            acct_count = st.conn.execute(
                "SELECT COUNT(*) FROM bank_accounts"
            ).fetchone()[0]
        chain = st.audit_log.verify_chain()
        return {
            "status": "online",
            "service": "Headwater Integrated AML Engine",
            "switch_mode": st.switch.mode,
            "audit_chain_valid": chain["chain_valid"],
            "database_stats": {
                "bank_accounts": acct_count,
                "transaction_edges": tx_count,
            },
        }

    @application.get("/api/v1/demo/scenarios")
    def list_demo_scenarios(request: Request):
        return request.app.state.scenarios

    @application.post("/api/v1/demo/reset")
    def reset_demo_database(req: DemoResetRequest, request: Request):
        st = request.app.state
        normalized_mode = req.mode.upper()
        if normalized_mode not in {"PROVENANCE", "LEGACY"}:
            raise HTTPException(
                status_code=400, detail="mode must be 'PROVENANCE' or 'LEGACY'"
            )
        old_conn: sqlite3.Connection | None = getattr(st, "conn", None)
        if old_conn is not None:
            old_conn.close()
        _bootstrap_runtime(
            request.app,
            db_path=st.db_path,
            mode=normalized_mode,
            crypto=st.crypto,
            seed=req.seed,
            force_reseed=True,
        )
        return {
            "status": "RESET_COMPLETE",
            "mode": st.switch.mode,
            "scenarios": list(st.scenarios.keys()),
        }

    @application.post("/api/v1/demo/approvals")
    def mint_demo_approvals(req: DemoApprovalMintRequest, request: Request):
        st = request.app.state
        tokens = []
        try:
            for approver_id in req.approver_ids:
                tokens.append(
                    st.approvals.issue_approval(approver_id, req.case_id, req.utr_ids)
                )
        except (ApprovalAuthorizationError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "case_id": req.case_id,
            "utr_ids": sorted({u for u in req.utr_ids if u}),
            "approvals": tokens,
        }

    @application.post("/api/v1/switch/mode")
    def toggle_switch_mode(req: SwitchModeRequest, request: Request):
        st = request.app.state
        try:
            st.switch.mode = req.mode
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        entry = st.audit_log.log_event(
            actor_id="SYSTEM_OPERATOR",
            action="SWITCH_MODE_TOGGLE",
            target_id=st.switch.mode,
            reason=f"ClearingSwitch mode updated to {st.switch.mode}",
        )
        return {
            "mode": st.switch.mode,
            "status": "UPDATED",
            "audit_entry_hash": entry["entry_hash"],
        }

    @application.post("/api/v1/switch/transfer")
    def ingest_live_transfer(req: TransferIngestRequest, request: Request):
        st = request.app.state
        with st.db_lock:
            try:
                edge = st.switch.process_transfer(
                    utr_id=req.utr_id,
                    from_account_id=req.from_account_id,
                    to_account_id=req.to_account_id,
                    amount_paise=req.amount_paise,
                    timestamp_ms=req.timestamp_ms,
                    channel=req.channel,
                    initiation_point_id=req.initiation_point_id,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        has_blob = len(edge.encrypted_provenance) > 0
        return {
            "status": "INGESTED",
            "switch_mode": st.switch.mode,
            "utr_id": edge.utr_id,
            "from_hash": edge.from_hash,
            "to_hash": edge.to_hash,
            "amount_paise": edge.amount_paise,
            "has_provenance_blob": has_blob,
            "provenance_encrypted": has_blob,
        }

    @application.post("/api/v1/trace")
    def trace_transaction(req: TraceRequest, request: Request):
        st = request.app.state
        try:
            config = InvestigationConfig(
                suspect_hash=req.suspect_hash,
                anchor_time_ms=req.anchor_time_ms,
                anchor_amount_paise=req.anchor_amount_paise,
                max_depth=req.max_depth,
            )
            with st.db_lock:
                raw_result = investigate(st.repo, config)
                siblings = find_hidden_siblings(
                    st.repo, raw_result, window_ms=req.sibling_window_ms
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        payload = raw_result.to_dict()
        _enrich_edges_with_provenance_flags(st.conn, st.db_lock, payload)
        for path_dict in payload.get("paths", []):
            path_dict["path_velocity"] = compute_path_velocity(path_dict)
        payload["hidden_siblings"] = siblings
        payload["mermaid_diagram"] = to_mermaid(raw_result)
        elapsed_ms = float(payload.get("metrics", {}).get("elapsed_ms", 0.0))
        if elapsed_ms > 0:
            st.trace_latencies_ms.append(elapsed_ms)
            if len(st.trace_latencies_ms) > 200:
                del st.trace_latencies_ms[:-200]
        return payload

    @application.post("/api/v1/trace/forward")
    def trace_forward_contagion(req: ForwardTraceRequest, request: Request):
        st = request.app.state
        try:
            config = ForwardTraceConfig(
                source_hash=req.source_hash,
                anchor_time_ms=req.anchor_time_ms,
                anchor_amount_paise=req.anchor_amount_paise,
                max_depth=req.max_depth,
            )
            with st.db_lock:
                res = trace_forward(st.repo, config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        payload = res.to_dict()
        _enrich_edges_with_provenance_flags(st.conn, st.db_lock, payload)
        payload["mermaid_diagram"] = to_mermaid(res)
        return payload

    @application.post("/api/v1/trace/bridge")
    def trace_bridge_between(req: BridgeTraceRequest, request: Request):
        st = request.app.state
        try:
            with st.db_lock:
                res = trace_between(
                    repo=st.repo,
                    source_hash=req.source_hash,
                    target_hash=req.target_hash,
                    start_time_ms=req.start_time_ms,
                    end_time_ms=req.end_time_ms,
                    amount_paise=req.amount_paise,
                    max_depth=req.max_depth,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        payload = res.to_dict()
        _enrich_edges_with_provenance_flags(st.conn, st.db_lock, payload)
        try:
            payload["mermaid_diagram"] = to_mermaid(res)
        except TypeError:
            pass
        return payload

    @application.post("/api/v1/campaign/investigate")
    def run_campaign_fusion(req: CampaignRequest, request: Request):
        st = request.app.state
        try:
            configs = [
                InvestigationConfig(
                    suspect_hash=a.suspect_hash,
                    anchor_time_ms=a.anchor_time_ms,
                    anchor_amount_paise=a.anchor_amount_paise,
                    max_depth=a.max_depth,
                )
                for a in req.anchors
            ]
            with st.db_lock:
                res = investigate_campaign(
                    repo=st.repo,
                    anchors=configs,
                    min_shared_suspects=req.min_shared_suspects,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        payload = res.to_dict()
        _enrich_edges_with_provenance_flags(st.conn, st.db_lock, payload)
        payload["mermaid_diagram"] = to_mermaid(res)
        return payload

    @application.post("/api/v1/unmask")
    def break_glass_unmask(req: UnmaskRequest, request: Request):
        st = request.app.state
        approval_dicts = [a.model_dump() for a in req.approvals]

        # 1. Verify 2-of-3 multi-party cryptographic gate FIRST (zero audit writes on failure)
        try:
            verified_approvers = st.approvals.verify_approvals(
                approval_dicts,
                case_id=req.case_id,
                utr_ids=req.utr_ids,
                min_required=2,
            )
        except ApprovalAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc))

        # 2. Fetch transaction edges under lock
        rows_by_utr: dict[str, tuple[Any, ...]] = {}
        with st.db_lock:
            placeholders = ",".join("?" for _ in req.utr_ids)
            rows = st.conn.execute(
                f"SELECT utr_id, from_hash, to_hash, amount_paise, origin_bank_id, encrypted_provenance "
                f"FROM transaction_edges WHERE utr_id IN ({placeholders})",
                req.utr_ids,
            ).fetchall()
            for r in rows:
                rows_by_utr[r[0]] = r

        if not rows_by_utr:
            raise HTTPException(
                status_code=404,
                detail=f"None of the requested UTRs were found: {req.utr_ids}",
            )

        results: list[dict[str, Any]] = []
        for utr_id in req.utr_ids:
            row = rows_by_utr.get(utr_id)
            if row is None:
                results.append({"utr_id": utr_id, "status": "NOT_FOUND"})
                continue

            _, from_hash, to_hash, amount_paise, origin_bank_id, encrypted_blob = row
            blob_bytes = bytes(encrypted_blob) if encrypted_blob is not None else b""

            try:
                decrypted = st.crypto.decrypt_provenance(utr_id, blob_bytes)
            except ProvenanceTamperError as exc:
                raise HTTPException(status_code=422, detail=str(exc))

            if decrypted == STRIPPED_BY_LEGACY_HUB:
                audit_entry = st.audit_log.log_event(
                    actor_id=req.investigator_id,
                    action="BREAK_GLASS_UNMASK_LEGACY_STRIPPED",
                    target_id=utr_id,
                    case_id=req.case_id,
                    reason=f"{req.reason} [approvers={','.join(verified_approvers)}]",
                )
                results.append(
                    {
                        "utr_id": utr_id,
                        "status": STRIPPED_BY_LEGACY_HUB,
                        "origin_bank_id": origin_bank_id,
                        "amount_paise": amount_paise,
                        "decrypted_provenance": None,
                        "audit_entry_hash": audit_entry["entry_hash"],
                        "audit_record_id": audit_entry["id"],
                    }
                )
            else:
                assert isinstance(decrypted, dict)
                st.branch_store.record_unmasked(
                    utr_id=utr_id,
                    case_id=req.case_id,
                    origin_bank_id=origin_bank_id,
                    amount_paise=int(amount_paise),
                    provenance=decrypted,
                )
                audit_entry = st.audit_log.log_event(
                    actor_id=req.investigator_id,
                    action="BREAK_GLASS_UNMASK",
                    target_id=utr_id,
                    case_id=req.case_id,
                    reason=f"{req.reason} [approvers={','.join(verified_approvers)}]",
                )
                results.append(
                    {
                        "utr_id": utr_id,
                        "status": "UNMASKED",
                        "from_hash": from_hash,
                        "to_hash": to_hash,
                        "origin_bank_id": origin_bank_id,
                        "amount_paise": amount_paise,
                        "decrypted_provenance": decrypted,
                        "audit_entry_hash": audit_entry["entry_hash"],
                        "audit_record_id": audit_entry["id"],
                    }
                )

        return {
            "status": "COMPLETED",
            "case_id": req.case_id,
            "investigator_id": req.investigator_id,
            "verified_approvers": verified_approvers,
            "results": results,
        }

    @application.get("/api/v1/audit/logs")
    def get_audit_logs(request: Request, limit: int = 100, case_id: str | None = None):
        entries = request.app.state.audit_log.list_entries(limit=limit, case_id=case_id)
        return {"count": len(entries), "entries": entries}

    @application.get("/api/v1/audit/verify")
    def verify_audit_log(request: Request):
        return request.app.state.audit_log.verify_chain()

    @application.get("/api/v1/analytics/branches")
    def get_hot_branches(request: Request):
        branches = request.app.state.branch_store.compute_hot_branches()
        return {"count": len(branches), "branches": branches}

    application.include_router(create_workbench_router())

    return application


app = create_app()