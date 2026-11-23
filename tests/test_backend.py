from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from Backend.audit_log import HashChainedAuditLog
from Backend.crypto_vault import (
    STRIPPED_BY_LEGACY_HUB,
    ApprovalRegistry,
    HeadwaterProvenanceCrypto,
    ProvenanceTamperError,
)
from Backend.main import create_app
from simulator.protocols import ProvenanceCrypto


def test_crypto_protocol_and_aad_tamper_detection():
    crypto = HeadwaterProvenanceCrypto()
    assert isinstance(crypto, ProvenanceCrypto)

    utr = "UTR-TEST-001"
    payload = {"home_branch_code": "BANKA-BR042", "account_age_days": 3}
    blob = crypto.encrypt_provenance(utr, payload)
    assert isinstance(blob, bytes) and len(blob) > 28

    # Valid round-trip
    assert crypto.decrypt_provenance(utr, blob) == payload

    # Wrong UTR (AAD binding failure)
    with pytest.raises(ProvenanceTamperError):
        crypto.decrypt_provenance("UTR-WRONG-999", blob)

    # Flipped ciphertext byte
    tampered = bytearray(blob)
    tampered[-1] ^= 0xFF
    with pytest.raises(ProvenanceTamperError):
        crypto.decrypt_provenance(utr, bytes(tampered))

    # Empty legacy payload
    assert crypto.decrypt_provenance(utr, b"") == STRIPPED_BY_LEGACY_HUB

    # Empty UTR rejected
    with pytest.raises(ValueError):
        crypto.encrypt_provenance("", payload)


def test_multiparty_approval_gate_and_audit_log_isolation(tmp_path):
    db_file = tmp_path / "gate_test.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")
    registry = ApprovalRegistry()

    with TestClient(app) as client:
        scenarios = client.get("/api/v1/demo/scenarios").json()
        utr = scenarios["mule_ring_br042"]["utr_ids"]["hop1"]
        case_id = "CASE-GATE-01"

        # 1. Zero approvals -> 403, zero audit rows
        res = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [utr],
                "investigator_id": "OFFICER_07",
                "case_id": case_id,
                "reason": "Testing zero approvals",
                "approvals": [],
            },
        )
        assert res.status_code == 403
        assert client.get("/api/v1/audit/verify").json()["total_records"] == 0

        # 2. Only 1 approval -> 403
        tok1 = registry.issue_approval("BANK_FRAUD_OFFICER", case_id, [utr])
        res = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [utr],
                "investigator_id": "OFFICER_07",
                "case_id": case_id,
                "reason": "Testing single approval",
                "approvals": [tok1],
            },
        )
        assert res.status_code == 403
        assert client.get("/api/v1/audit/verify").json()["total_records"] == 0

        # 3. Duplicate approver -> 403
        res = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [utr],
                "investigator_id": "OFFICER_07",
                "case_id": case_id,
                "reason": "Testing duplicate approver",
                "approvals": [tok1, tok1],
            },
        )
        assert res.status_code == 403

        # 4. Tampered signature -> 403
        bad_tok2 = {"approver_id": "REGULATOR_RBI", "signature": "00" * 32}
        res = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [utr],
                "investigator_id": "OFFICER_07",
                "case_id": case_id,
                "reason": "Testing tampered signature",
                "approvals": [tok1, bad_tok2],
            },
        )
        assert res.status_code == 403

        # 5. Two distinct valid approvals -> 200 and 1 audit record
        tok2 = registry.issue_approval("REGULATOR_RBI", case_id, [utr])
        res = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [utr],
                "investigator_id": "OFFICER_07",
                "case_id": case_id,
                "reason": "Authorized 2-of-3 disclosure",
                "approvals": [tok1, tok2],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["results"][0]["status"] == "UNMASKED"
        assert (
            body["results"][0]["decrypted_provenance"]["home_branch_code"]
            == "BANKA-BR042"
        )
        verify = client.get("/api/v1/audit/verify").json()
        assert verify["chain_valid"] is True
        assert verify["total_records"] == 1


def test_audit_log_concurrency_and_tamper_detection(tmp_path):
    db_file = tmp_path / "audit_concurrent.db"
    audit = HashChainedAuditLog(db_path=db_file)

    try:
        def _worker(tid: int) -> None:
            for i in range(10):
                audit.log_event(
                    actor_id=f"WORKER_{tid}",
                    action="CONCURRENT_TEST",
                    target_id=f"UTR-{tid}-{i}",
                    case_id="CASE-CONC",
                    reason="Thread safety verification",
                )

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_worker, range(8)))

        status = audit.verify_chain()
        assert status["chain_valid"] is True
        assert status["total_records"] == 80

        # 1. Detect middle-row SQL UPDATE
        conn = sqlite3.connect(str(db_file))
        try:
            with conn:
                conn.execute("UPDATE audit_logs SET reason = 'FORGED' WHERE id = 40")
        finally:
            conn.close()

        tampered_update = audit.verify_chain()
        assert tampered_update["chain_valid"] is False
        assert tampered_update["tampered_record_id"] == 40
    finally:
        audit.close()

    # Separate DB for middle-row & trailing-row DELETE detection
    db_file_del = tmp_path / "audit_delete.db"
    audit_del = HashChainedAuditLog(db_path=db_file_del)
    try:
        for i in range(5):
            audit_del.log_event(
                actor_id="OFFICER", action="TEST", target_id=f"U{i}", reason="init"
            )
        assert audit_del.verify_chain()["chain_valid"] is True

        # 2. Detect trailing/last-row SQL DELETE via sqlite_sequence
        conn_del = sqlite3.connect(str(db_file_del))
        try:
            with conn_del:
                conn_del.execute("DELETE FROM audit_logs WHERE id = 5")
            tail_deleted = audit_del.verify_chain()
            assert tail_deleted["chain_valid"] is False
            assert tail_deleted["tampered_record_id"] == 5

            # 3. Detect middle-row SQL DELETE
            with conn_del:
                conn_del.execute("DELETE FROM audit_logs WHERE id = 2")
            mid_deleted = audit_del.verify_chain()
            assert mid_deleted["chain_valid"] is False
            assert mid_deleted["tampered_record_id"] == 2
        finally:
            conn_del.close()
    finally:
        audit_del.close()


def test_full_three_layer_provenance_flow_and_analytics(tmp_path):
    db_file = tmp_path / "e2e_provenance.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")

    with TestClient(app) as client:
        # Before unmasking, branches endpoint MUST be empty (zero raw bank_accounts leak)
        pre_branches = client.get("/api/v1/analytics/branches").json()
        assert pre_branches["count"] == 0
        assert pre_branches["branches"] == []

        scenarios = client.get("/api/v1/demo/scenarios").json()
        mr = scenarios["mule_ring_br042"]
        sr = scenarios["split_recombine"]

        # Trace mule_ring_br042
        trace_res = client.post(
            "/api/v1/trace",
            json={
                "suspect_hash": mr["suspect_hash"],
                "anchor_time_ms": mr["anchor_time_ms"],
                "anchor_amount_paise": mr["anchor_amount_paise"],
                "max_depth": 5,
            },
        )
        assert trace_res.status_code == 200
        trace_data = trace_res.json()
        assert len(trace_data["paths"]) >= 1
        top_path = trace_data["paths"][0]
        assert len(top_path["edges"]) == 4
        assert all(e["has_provenance_blob"] is True for e in top_path["edges"])
        assert all(e["provenance_locked"] is True for e in top_path["edges"])

        # K1 (UTR-MR-K1) must be discovered in hidden_siblings; B, C, D must NOT be flagged
        sibling_utrs = {s["utr_id"] for s in trace_data["hidden_siblings"]}
        assert mr["utr_ids"]["accomplice"] in sibling_utrs
        chain_utrs = {
            mr["utr_ids"]["hop1"],
            mr["utr_ids"]["hop2"],
            mr["utr_ids"]["hop3"],
            mr["utr_ids"]["hop4"],
        }
        assert sibling_utrs.isdisjoint(chain_utrs)

        # Mint 2-of-3 approvals via demo helper and unmask mule_ring + split_recombine UTRs
        target_utrs = [
            mr["utr_ids"]["hop1"],
            mr["utr_ids"]["hop2"],
            sr["utr_ids"]["leg_1"],
        ]
        mint = client.post(
            "/api/v1/demo/approvals",
            json={
                "case_id": "CASE-BR042",
                "utr_ids": target_utrs,
                "approver_ids": ["BANK_FRAUD_OFFICER", "CYBERCRIME_IO"],
            },
        ).json()

        unmask = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": target_utrs,
                "investigator_id": "OFFICER_07",
                "case_id": "CASE-BR042",
                "reason": "Court-authorized cluster analysis",
                "approvals": mint["approvals"],
            },
        )
        assert unmask.status_code == 200
        unmask_results = {r["utr_id"]: r for r in unmask.json()["results"]}
        hop1_prov = unmask_results[mr["utr_ids"]["hop1"]]["decrypted_provenance"]
        assert hop1_prov["home_branch_code"] == "BANKA-BR042"
        assert hop1_prov["branch_district"] == "Chennai"
        assert hop1_prov["initiation_district"] == "Thiruvananthapuram"

        # Now Hot Bank Branches leaderboard must rank BANKA-BR042 #1
        branches = client.get("/api/v1/analytics/branches").json()["branches"]
        assert len(branches) >= 1
        assert branches[0]["home_branch_code"] == "BANKA-BR042"
        assert branches[0]["flagged_utr_count"] == 3
        assert branches[0]["district_mismatch_rate"] > 0
        assert branches[0]["avg_account_age_days"] <= 5.0


def test_legacy_mode_stripping_and_restart_manifest_persistence(tmp_path):
    db_file = tmp_path / "legacy_restart.db"
    app_legacy = create_app(db_path=db_file, mode="LEGACY")

    with TestClient(app_legacy) as client:
        scenarios = client.get("/api/v1/demo/scenarios").json()
        mr = scenarios["mule_ring_br042"]
        hop1_utr = mr["utr_ids"]["hop1"]

        trace_data = client.post(
            "/api/v1/trace",
            json={
                "suspect_hash": mr["suspect_hash"],
                "anchor_time_ms": mr["anchor_time_ms"],
                "anchor_amount_paise": mr["anchor_amount_paise"],
                "max_depth": 5,
            },
        ).json()
        top_edges = trace_data["paths"][0]["edges"]
        assert all(e["has_provenance_blob"] is False for e in top_edges)
        assert all(e["provenance_locked"] is False for e in top_edges)

        mint = client.post(
            "/api/v1/demo/approvals",
            json={"case_id": "CASE-LEG", "utr_ids": [hop1_utr]},
        ).json()
        unmask = client.post(
            "/api/v1/unmask",
            json={
                "utr_ids": [hop1_utr],
                "investigator_id": "OFFICER_07",
                "case_id": "CASE-LEG",
                "reason": "Inspecting legacy stripped hub",
                "approvals": mint["approvals"],
            },
        ).json()
        assert unmask["results"][0]["status"] == STRIPPED_BY_LEGACY_HUB
        assert unmask["results"][0]["decrypted_provenance"] is None

    # Re-open existing DB on a fresh app instance -> manifest must still be persisted
    app_restarted = create_app(db_path=db_file, mode="LEGACY")
    with TestClient(app_restarted) as client2:
        reloaded = client2.get("/api/v1/demo/scenarios").json()
        assert set(reloaded.keys()) == {
            "mule_ring_br042",
            "split_recombine",
            "round_trip_cycle",
            "supernode_refund",
            "friend_bill_split",
            "commingled_salary",
        }


def test_phase2_endpoints_validation_and_cors(tmp_path):
    db_file = tmp_path / "phase2_cors.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")

    with TestClient(app) as client:
        scenarios = client.get("/api/v1/demo/scenarios").json()
        mr = scenarios["mule_ring_br042"]

        trace_data = client.post(
            "/api/v1/trace",
            json={
                "suspect_hash": mr["suspect_hash"],
                "anchor_time_ms": mr["anchor_time_ms"],
                "anchor_amount_paise": mr["anchor_amount_paise"],
                "max_depth": 5,
            },
        ).json()
        origin_hash = trace_data["paths"][0]["edges"][0]["from_hash"]

        # Forward trace
        fwd = client.post(
            "/api/v1/trace/forward",
            json={
                "source_hash": origin_hash,
                "anchor_time_ms": mr["anchor_time_ms"] - 20 * 60_000,
                "anchor_amount_paise": 10_150_000,
                "max_depth": 5,
            },
        )
        assert fwd.status_code == 200

        # Bridge trace
        bridge = client.post(
            "/api/v1/trace/bridge",
            json={
                "source_hash": origin_hash,
                "target_hash": mr["suspect_hash"],
                "start_time_ms": mr["anchor_time_ms"] - 25 * 60_000,
                "end_time_ms": mr["anchor_time_ms"],
                "amount_paise": mr["anchor_amount_paise"],
                "max_depth": 6,
            },
        )
        assert bridge.status_code == 200

        # Campaign fusion
        camp = client.post(
            "/api/v1/campaign/investigate",
            json={
                "anchors": [
                    {
                        "suspect_hash": mr["suspect_hash"],
                        "anchor_time_ms": mr["anchor_time_ms"],
                        "anchor_amount_paise": mr["anchor_amount_paise"],
                    }
                ],
                "min_shared_suspects": 1,
            },
        )
        assert camp.status_code == 200

        # Audit logs & OpenAPI schema
        assert client.get("/api/v1/audit/logs").status_code == 200
        assert client.get("/openapi.json").status_code == 200

        # Input validation (never 500)
        bad_empty = client.post(
            "/api/v1/trace",
            json={"suspect_hash": "", "anchor_amount_paise": 1000},
        )
        assert bad_empty.status_code in (400, 422)

        bad_window = client.post(
            "/api/v1/trace/bridge",
            json={
                "source_hash": "a",
                "target_hash": "b",
                "start_time_ms": 2000,
                "end_time_ms": 1000,
                "amount_paise": 1000,
            },
        )
        assert bad_window.status_code in (400, 422)

        # CORS header verification
        cors_res = client.options(
            "/api/v1/trace",
            headers={
                "Origin": "http://localhost:5500",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert cors_res.headers.get("access-control-allow-origin") == "*"