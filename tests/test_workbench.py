from __future__ import annotations

from fastapi.testclient import TestClient

from Backend.main import create_app


def test_workbench_zero_audit_on_boot_and_seeded_cases(tmp_path):
    db_file = tmp_path / "workbench_boot.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")

    with TestClient(app) as client:
        # Must preserve zero-audit and zero-branch-leak invariants at boot
        verify = client.get("/api/v1/audit/verify").json()
        assert verify["chain_valid"] is True
        assert verify["total_records"] == 0
        assert client.get("/api/v1/analytics/branches").json()["count"] == 0

        # 6 seeded cases matching the 6 scenarios
        cases_res = client.get("/api/v1/cases").json()
        assert cases_res["count"] == 6
        case_ids = {c["case_id"] for c in cases_res["cases"]}
        assert "CASE-2041" in case_ids
        assert "CASE-2027" in case_ids

        # Overview KPIs and Consortium Health
        overview = client.get("/api/v1/workbench/overview").json()
        assert overview["kpis"]["open_cases"] == 6
        assert overview["kpis"]["critical_high"] == 3
        assert len(overview["consortium_nodes"]) == 3
        assert {n["node"] for n in overview["consortium_nodes"]} == {
            "BANK_A",
            "BANK_B",
            "BANK_C",
        }


def test_workbench_cases_crud_and_assignment(tmp_path):
    db_file = tmp_path / "workbench_cases.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")

    with TestClient(app) as client:
        # Filter by risk
        crit = client.get("/api/v1/cases", params={"risk": "CRITICAL"}).json()
        assert crit["count"] == 1
        assert crit["cases"][0]["case_id"] == "CASE-2041"

        # Assign CASE-2027
        assign = client.patch(
            "/api/v1/cases/CASE-2027",
            json={"owner": "OFFICER_07", "status": "Tracing"},
        )
        assert assign.status_code == 200
        assert assign.json()["owner"] == "OFFICER_07"
        assert assign.json()["status"] == "Tracing"

        # Create custom case
        mr = client.get("/api/v1/demo/scenarios").json()["mule_ring_br042"]
        created = client.post(
            "/api/v1/cases",
            json={
                "title": "Custom Wire Funnel",
                "typology": "Mule Ring",
                "risk": "HIGH",
                "exposure_paise": 7_500_000,
                "owner": "OFFICER_07",
                "suspect_hash": mr["suspect_hash"],
                "anchor_time_ms": mr["anchor_time_ms"],
            },
        )
        assert created.status_code == 200
        assert created.json()["case_id"].startswith("CASE-")
        assert client.get("/api/v1/cases").json()["count"] == 7


def test_workbench_break_glass_queue_lifecycle(tmp_path):
    db_file = tmp_path / "workbench_approvals.db"
    app = create_app(db_path=db_file, mode="PROVENANCE")

    with TestClient(app) as client:
        reqs = client.get("/api/v1/approvals/requests").json()
        assert reqs["count"] == 2
        by_id = {r["request_id"]: r for r in reqs["requests"]}
        assert by_id["BG-0097"]["status"] == "READY"
        assert by_id["BG-0096"]["status"] == "PENDING"

        # Trying to release BG-0096 with only 1 approval -> 403
        fail_rel = client.post(
            "/api/v1/approvals/requests/BG-0096/release",
            json={"investigator_id": "OFFICER_03"},
        )
        assert fail_rel.status_code == 403

        # Duplicate approver BANK_FRAUD_OFFICER -> 403
        dup = client.post(
            "/api/v1/approvals/requests/BG-0096/approve",
            json={"approver_id": "BANK_FRAUD_OFFICER"},
        )
        assert dup.status_code == 403

        # 2nd valid approver -> READY
        ok_app = client.post(
            "/api/v1/approvals/requests/BG-0096/approve",
            json={"approver_id": "REGULATOR_RBI"},
        )
        assert ok_app.status_code == 200
        assert ok_app.json()["status"] == "READY"
        assert ok_app.json()["approval_count"] == 2

        # Release BG-0097 -> UNMASKED + Hot Branch populated + valid audit chain
        rel = client.post(
            "/api/v1/approvals/requests/BG-0097/release",
            json={"investigator_id": "OFFICER_07"},
        )
        assert rel.status_code == 200
        body = rel.json()
        assert body["request"]["status"] == "RELEASED"
        assert len(body["results"]) >= 4
        assert all(r["status"] == "UNMASKED" for r in body["results"])

        branches = client.get("/api/v1/analytics/branches").json()["branches"]
        assert len(branches) >= 1
        assert branches[0]["home_branch_code"] == "BANKA-BR042"

        verify = client.get("/api/v1/audit/verify").json()
        assert verify["chain_valid"] is True
        assert verify["total_records"] >= 5
