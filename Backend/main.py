import hashlib
import hmac
import sqlite3
import time
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from graph_engine.models import ForwardTraceConfig, InvestigationConfig
from graph_engine.repository import SQLiteGraphRepository
from graph_engine.traversal import investigate
from graph_engine.forward import trace_forward, trace_between
from graph_engine.campaign import investigate_campaign
from graph_engine.export import to_mermaid

from simulator.bank_store import BankStore
from simulator.switch import ClearingSwitch
from simulator.seeder import SeedManifest, seed_demo_database

from crypto_vault import encrypt_provenance, decrypt_provenance
from audit_log import HashChainedAuditLog
from analytics import enrich_investigation_result

app = FastAPI(
    title="Headwater AML Provenance & Intelligence API",
    description="Full Integrated Stack: Simulator (M1) + Temporal Graph Engine (M2) + Crypto/Audit/Analytics (M3)",
)

# =====================================================================
# 1. REAL AES-256-GCM + HMAC-SHA256 ADAPTER FOR MEMBER 1'S SWITCH
# =====================================================================
class HeadwaterProvenanceCrypto:
    """Implements Member 1's ProvenanceCrypto protocol using Member 3's real AES-256-GCM."""

    _ACCOUNT_HMAC_KEY = b"headwater-account-hmac-secret-v1"

    def hash_account(self, account_id: str) -> str:
        if not account_id:
            raise ValueError("account_id must be non-empty")
        return hmac.new(
            self._ACCOUNT_HMAC_KEY,
            account_id.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def encrypt_provenance(self, utr_id: str, payload: dict[str, object]) -> bytes:
        return encrypt_provenance(dict(payload), associated_data=utr_id)


# =====================================================================
# 2. DATABASE INITIALIZATION & 3-BANK DETERMINISTIC SEEDING
# =====================================================================
DB_PATH = Path("headwater_aml.db")
crypto_adapter = HeadwaterProvenanceCrypto()
SEED_MANIFEST: SeedManifest | None = None

if not DB_PATH.exists():
    SEED_MANIFEST = seed_demo_database(
        DB_PATH,
        crypto=crypto_adapter,
        mode="PROVENANCE",
        seed=42,
    )

shared_conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
repo = SQLiteGraphRepository(connection=shared_conn, init_schema=True)
bank_store = BankStore(connection=shared_conn)
clearing_switch = ClearingSwitch(
    repo=repo,
    bank_store=bank_store,
    crypto=crypto_adapter,
    supernode_threshold=500,
    mode="PROVENANCE",
)
audit_log = HashChainedAuditLog(connection=shared_conn)

AUTHORIZED_INVESTIGATORS = {"OFFICER_07", "OFFICER_12", "ADMIN_01"}


# =====================================================================
# 3. REQUEST SCHEMAS
# =====================================================================
class TraceRequest(BaseModel):
    suspect_hash: str = Field(..., description="Account hash of the suspect")
    anchor_time_ms: int = Field(default=1_795_332_000_000)
    anchor_amount_paise: int = Field(..., gt=0, example=10000000)
    max_depth: int = Field(default=5, ge=1, le=10)
    accomplice_k_threshold: int = Field(default=1, ge=1)


class ForwardTraceRequest(BaseModel):
    source_hash: str
    anchor_time_ms: int = Field(default=1_795_332_000_000)
    anchor_amount_paise: int = Field(..., gt=0, example=10000000)
    max_depth: int = Field(default=5, ge=1, le=10)


class BridgeTraceRequest(BaseModel):
    source_hash: str
    target_hash: str
    start_time_ms: int = Field(default=1_795_330_000_000)
    end_time_ms: int = Field(default=1_795_332_000_000)
    amount_paise: int = Field(..., gt=0, example=10000000)
    max_depth: int = Field(default=6, ge=1, le=10)


class CampaignRequest(BaseModel):
    anchors: list[TraceRequest]
    min_shared_suspects: int = Field(default=2, ge=1)


class TransferIngestRequest(BaseModel):
    utr_id: str = Field(..., example="UTR-LIVE-9001")
    from_account_id: str = Field(..., example="BANKA-ACC-000001")
    to_account_id: str = Field(..., example="BANKB-ACC-000002")
    amount_paise: int = Field(..., gt=0, example=250000)
    timestamp_ms: int = Field(default=1_795_332_060_000)
    channel: str = Field(default="IMPS", example="IMPS")
    initiation_point_id: str = Field(default="IMPS-CHN-901", example="IMPS-CHN-901")


class UnmaskRequest(BaseModel):
    utr_id: str = Field(..., example="UTR-MR-HOP-4")
    investigator_id: str = Field(..., example="OFFICER_07")
    case_id: str = Field(..., example="CASE-2026-104")
    reason: str = Field(..., min_length=5, example="Suspected layered mule ring across 3 banks")


class SwitchModeRequest(BaseModel):
    mode: str = Field(..., example="PROVENANCE", description="LEGACY or PROVENANCE")


# =====================================================================
# 4. API ENDPOINTS (M1 + M2 + M3 INTEGRATED)
# =====================================================================
@app.get("/")
def health_check():
    tx_count = shared_conn.execute("SELECT COUNT(*) FROM transaction_edges").fetchone()[0]
    acct_count = shared_conn.execute("SELECT COUNT(*) FROM bank_accounts").fetchone()[0]
    return {
        "status": "online",
        "service": "Headwater Integrated AML Engine (M1 + M2 + M3)",
        "switch_mode": clearing_switch.mode,
        "database_stats": {
            "bank_accounts": acct_count,
            "transaction_edges": tx_count,
        },
    }


@app.get("/api/v1/demo/scenarios")
def list_demo_scenarios():
    """Returns exact suspect_hash, anchor_time_ms, and UTR IDs for all 6 planted scenarios."""
    if SEED_MANIFEST is None:
        return {
            "note": "Database loaded from existing file. Delete headwater_aml.db and restart to regenerate manifest."
        }
    return {
        name: {
            "suspect_account_id": m.suspect_account_id,
            "suspect_hash": m.suspect_hash,
            "anchor_time_ms": m.anchor_time_ms,
            "anchor_amount_paise": m.anchor_amount_paise,
            "utr_ids": m.utr_ids,
        }
        for name, m in SEED_MANIFEST.scenarios.items()
    }


@app.post("/api/v1/switch/mode")
def toggle_switch_mode(req: SwitchModeRequest):
    """Toggles Member 1's live ClearingSwitch between LEGACY and PROVENANCE modes."""
    try:
        clearing_switch.mode = req.mode
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    entry = audit_log.log_event(
        actor_id="SYSTEM_OPERATOR",
        action="SWITCH_MODE_TOGGLE",
        target_id=clearing_switch.mode,
        reason=f"ClearingSwitch mode updated to {clearing_switch.mode}",
    )
    return {
        "mode": clearing_switch.mode,
        "status": "UPDATED",
        "audit_entry_hash": entry["entry_hash"],
    }


@app.post("/api/v1/switch/transfer")
def ingest_live_transfer(req: TransferIngestRequest):
    """Submits a live interbank transfer through Member 1's ClearingSwitch."""
    try:
        edge = clearing_switch.process_transfer(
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

    return {
        "status": "INGESTED",
        "switch_mode": clearing_switch.mode,
        "utr_id": edge.utr_id,
        "from_hash": edge.from_hash,
        "to_hash": edge.to_hash,
        "amount_paise": edge.amount_paise,
        "provenance_encrypted": len(edge.encrypted_provenance) > 0,
    }


@app.post("/api/v1/trace")
def trace_transaction(req: TraceRequest):
    """Runs Member 2's Reverse Temporal Beam Search + Member 3's Hot Branch & Accomplice Analytics."""
    config = InvestigationConfig(
        suspect_hash=req.suspect_hash,
        anchor_time_ms=req.anchor_time_ms,
        anchor_amount_paise=req.anchor_amount_paise,
        max_depth=req.max_depth,
    )
    raw_result = investigate(repo, config)
    enriched = enrich_investigation_result(
        raw_result,
        repo=repo,
        accomplice_k_threshold=req.accomplice_k_threshold,
    )
    enriched["mermaid_diagram"] = to_mermaid(raw_result)
    return enriched


@app.post("/api/v1/trace/forward")
def trace_forward_contagion(req: ForwardTraceRequest):
    config = ForwardTraceConfig(
        source_hash=req.source_hash,
        anchor_time_ms=req.anchor_time_ms,
        anchor_amount_paise=req.anchor_amount_paise,
        max_depth=req.max_depth,
    )
    res = trace_forward(repo, config)
    payload = res.to_dict()
    payload["mermaid_diagram"] = to_mermaid(res)
    return payload


@app.post("/api/v1/trace/bridge")
def trace_bridge_between(req: BridgeTraceRequest):
    return trace_between(
        repo=repo,
        source_hash=req.source_hash,
        target_hash=req.target_hash,
        start_time_ms=req.start_time_ms,
        end_time_ms=req.end_time_ms,
        amount_paise=req.amount_paise,
        max_depth=req.max_depth,
    ).to_dict()


@app.post("/api/v1/campaign/investigate")
def run_campaign_fusion(req: CampaignRequest):
    configs = [
        InvestigationConfig(
            suspect_hash=a.suspect_hash,
            anchor_time_ms=a.anchor_time_ms,
            anchor_amount_paise=a.anchor_amount_paise,
            max_depth=a.max_depth,
        )
        for a in req.anchors
    ]
    res = investigate_campaign(
        repo=repo,
        anchors=configs,
        min_shared_suspects=req.min_shared_suspects,
    )
    payload = res.to_dict()
    payload["mermaid_diagram"] = to_mermaid(res)
    return payload


@app.post("/api/v1/unmask")
def break_glass_unmask(req: UnmaskRequest):
    """Break-Glass AES-256-GCM decryption + private BankStore KYC resolution + SHA-256 audit log."""
    if req.investigator_id not in AUTHORIZED_INVESTIGATORS:
        audit_log.log_event(
            actor_id=req.investigator_id,
            action="BREAK_GLASS_DENIED",
            target_id=req.utr_id,
            case_id=req.case_id,
            reason=req.reason,
        )
        raise HTTPException(
            status_code=403,
            detail=f"Investigator {req.investigator_id!r} is not authorized for Break-Glass unmasking.",
        )

    row = shared_conn.execute(
        "SELECT from_hash, to_hash, amount_paise, origin_bank_id, encrypted_provenance "
        "FROM transaction_edges WHERE utr_id = ?",
        (req.utr_id,),
    ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail=f"Transaction {req.utr_id!r} not found.")

    from_hash, to_hash, amount_paise, origin_bank_id, encrypted_blob = row

    if not encrypted_blob:
        raise HTTPException(
            status_code=400,
            detail="Transaction was processed in LEGACY mode (no encrypted provenance stored).",
        )

    try:
        decrypted_data = decrypt_provenance(bytes(encrypted_blob), associated_data=req.utr_id)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Cryptographic integrity failure during unmasking: {type(exc).__name__}",
        )

    # Resolve sender & receiver private KYC records from Member 1's BankStore
    sender_acct = bank_store.get_account_by_hash(from_hash)
    receiver_acct = bank_store.get_account_by_hash(to_hash)

    audit_entry = audit_log.log_event(
        actor_id=req.investigator_id,
        action="BREAK_GLASS_UNMASK",
        target_id=req.utr_id,
        case_id=req.case_id,
        reason=req.reason,
    )

    return {
        "status": "UNMASKED",
        "utr_id": req.utr_id,
        "investigator_id": req.investigator_id,
        "case_id": req.case_id,
        "transaction_summary": {
            "from_hash": from_hash,
            "to_hash": to_hash,
            "amount_paise": amount_paise,
            "origin_bank_id": origin_bank_id,
        },
        "decrypted_provenance": decrypted_data,
        "resolved_kyc": {
            "sender": {
                "account_id": sender_acct.account_id,
                "customer_name": sender_acct.customer_name,
                "bank_id": sender_acct.bank_id,
                "home_branch_code": sender_acct.home_branch_code,
                "branch_district": sender_acct.branch_district,
            }
            if sender_acct
            else None,
            "receiver": {
                "account_id": receiver_acct.account_id,
                "customer_name": receiver_acct.customer_name,
                "bank_id": receiver_acct.bank_id,
                "home_branch_code": receiver_acct.home_branch_code,
                "branch_district": receiver_acct.branch_district,
            }
            if receiver_acct
            else None,
        },
        "audit_entry_hash": audit_entry["entry_hash"],
        "audit_record_id": audit_entry["id"],
    }


@app.get("/api/v1/audit/verify")
def verify_audit_log():
    return audit_log.verify_chain()