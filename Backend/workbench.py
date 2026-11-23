"""Lightweight SQLite-backed Workbench persistence for Cases, Break-Glass Approvals, and Consortium Health."""

from __future__ import annotations

import json
import sqlite3
import statistics
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from Backend.crypto_vault import (
    STRIPPED_BY_LEGACY_HUB,
    ApprovalAuthorizationError,
    ApprovalRegistry,
    ProvenanceTamperError,
)

WORKBENCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workbench_cases (
    case_id TEXT PRIMARY KEY,
    scenario_key TEXT,
    title TEXT NOT NULL,
    typology TEXT NOT NULL,
    risk TEXT NOT NULL CHECK (risk IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW')),
    exposure_paise INTEGER NOT NULL,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    sla_minutes INTEGER NOT NULL,
    suspect_hash TEXT NOT NULL,
    anchor_time_ms INTEGER NOT NULL,
    anchor_amount_paise INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS break_glass_requests (
    request_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    title TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    utr_ids_json TEXT NOT NULL,
    approvals_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'READY', 'RELEASED')),
    released_results_json TEXT,
    created_at_ms INTEGER NOT NULL
);
"""

_SEEDED_CASE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "case_id": "CASE-2041",
        "scenario_key": "mule_ring_br042",
        "title": "Mule Ring BR042",
        "typology": "Mule Ring",
        "risk": "CRITICAL",
        "owner": "OFFICER_07",
        "status": "Unmask pending",
        "sla_minutes": 72,
        "notes": "4-hop cold relay chain originating at BANKA-BR042 with hidden accomplice K1.",
    },
    {
        "case_id": "CASE-2038",
        "scenario_key": "split_recombine",
        "title": "Split & Recombine",
        "typology": "Split & Recombine",
        "risk": "HIGH",
        "owner": "OFFICER_03",
        "status": "Tracing",
        "sla_minutes": 42,
        "notes": "Four structured cold legs converging into a single suspect account within 15 minutes.",
    },
    {
        "case_id": "CASE-2036",
        "scenario_key": "round_trip_cycle",
        "title": "Round-Trip Cycle",
        "typology": "Round-Trip Cycle",
        "risk": "HIGH",
        "owner": "OFFICER_07",
        "status": "New lead",
        "sla_minutes": 185,
        "notes": "Cross-bank A->B->C->A layering cycle closed inside 15 minutes.",
    },
    {
        "case_id": "CASE-2031",
        "scenario_key": "supernode_refund",
        "title": "Supernode Refund",
        "typology": "Supernode Refund",
        "risk": "MEDIUM",
        "owner": "OFFICER_11",
        "status": "Review",
        "sla_minutes": 560,
        "notes": "High-degree merchant supernode refund alongside parallel cold inflow.",
    },
    {
        "case_id": "CASE-2029",
        "scenario_key": "friend_bill_split",
        "title": "Friend Bill Split",
        "typology": "Friend Bill Split",
        "risk": "LOW",
        "owner": "OFFICER_03",
        "status": "Likely benign",
        "sla_minutes": 1560,
        "notes": "Recurring 90-day peer transfers; low AML suspicion score.",
    },
    {
        "case_id": "CASE-2027",
        "scenario_key": "commingled_salary",
        "title": "Commingled Salary",
        "typology": "Commingled Salary",
        "risk": "LOW",
        "owner": "Unassigned",
        "status": "Triage",
        "sla_minutes": 1800,
        "notes": "Recurring payroll commingled with a fresh cold inflow 3 minutes before payout.",
    },
)


class CreateCaseRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    case_id: str | None = Field(default=None)
    title: str = Field(..., min_length=2)
    typology: str = Field(default="Mule Ring", min_length=2)
    risk: str = Field(default="HIGH")
    exposure_paise: int = Field(..., gt=0)
    owner: str = Field(default="OFFICER_07", min_length=1)
    status: str = Field(default="Tracing", min_length=1)
    sla_minutes: int = Field(default=240, ge=5)
    suspect_hash: str = Field(..., min_length=1)
    anchor_time_ms: int = Field(default=1_795_332_000_000, ge=0)
    anchor_amount_paise: int | None = Field(default=None, gt=0)
    scenario_key: str | None = Field(default=None)
    notes: str = Field(default="")


class UpdateCaseRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    owner: str | None = Field(default=None, min_length=1)
    status: str | None = Field(default=None, min_length=1)
    risk: str | None = Field(default=None)
    notes: str | None = Field(default=None)


class CreateBreakGlassRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    case_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=2)
    requested_by: str = Field(default="OFFICER_07", min_length=1)
    reason: str = Field(..., min_length=5)
    utr_ids: list[str] = Field(..., min_length=1)


class ApproveBreakGlassRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    approver_id: str = Field(..., min_length=1)


class ReleaseBreakGlassRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    investigator_id: str = Field(default="OFFICER_07", min_length=1)


class WorkbenchStore:
    """Thread-safe SQLite store for AML Cases and 2-of-3 Break-Glass approval queue."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: threading.RLock,
        scenarios: dict[str, Any],
        approvals: ApprovalRegistry,
    ) -> None:
        self._conn = connection
        self._lock = lock
        self._approvals = approvals
        with self._lock:
            self._conn.executescript(WORKBENCH_SCHEMA_SQL)
        self._seed_defaults_if_empty(scenarios)

    def _seed_defaults_if_empty(self, scenarios: dict[str, Any]) -> None:
        now_ms = int(time.time() * 1000)
        with self._lock:
            existing_cases = self._conn.execute(
                "SELECT COUNT(*) FROM workbench_cases"
            ).fetchone()[0]
            if existing_cases == 0 and scenarios:
                with self._conn:
                    for offset, spec in enumerate(_SEEDED_CASE_SPECS):
                        sc = scenarios.get(spec["scenario_key"])
                        if not sc:
                            continue
                        self._conn.execute(
                            """
                            INSERT INTO workbench_cases (
                                case_id, scenario_key, title, typology, risk,
                                exposure_paise, owner, status, sla_minutes,
                                suspect_hash, anchor_time_ms, anchor_amount_paise,
                                notes, created_at_ms
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                spec["case_id"],
                                spec["scenario_key"],
                                spec["title"],
                                spec["typology"],
                                spec["risk"],
                                int(sc["anchor_amount_paise"]),
                                spec["owner"],
                                spec["status"],
                                spec["sla_minutes"],
                                str(sc["suspect_hash"]),
                                int(sc["anchor_time_ms"]),
                                int(sc["anchor_amount_paise"]),
                                spec["notes"],
                                now_ms - (offset + 1) * 3_600_000,
                            ),
                        )

            existing_reqs = self._conn.execute(
                "SELECT COUNT(*) FROM break_glass_requests"
            ).fetchone()[0]
            if existing_reqs == 0 and scenarios:
                mr = scenarios.get("mule_ring_br042")
                sr = scenarios.get("split_recombine")
                seed_rows: list[tuple[Any, ...]] = []

                if mr:
                    mr_utrs = sorted(
                        {
                            u
                            for k, u in mr.get("utr_ids", {}).items()
                            if u and k in {"hop1", "hop2", "hop3", "hop4", "accomplice"}
                        }
                    )
                    if mr_utrs:
                        t1 = self._approvals.issue_approval(
                            "BANK_FRAUD_OFFICER", "CASE-2041", mr_utrs
                        )
                        t2 = self._approvals.issue_approval(
                            "REGULATOR_RBI", "CASE-2041", mr_utrs
                        )
                        approvals_list = [
                            {
                                **t1,
                                "approved_at_ms": now_ms - 18 * 60_000,
                                "key_fingerprint": t1["signature"][-4:].upper(),
                            },
                            {
                                **t2,
                                "approved_at_ms": now_ms - 11 * 60_000,
                                "key_fingerprint": t2["signature"][-4:].upper(),
                            },
                        ]
                        seed_rows.append(
                            (
                                "BG-0097",
                                "CASE-2041",
                                "Mule Ring BR042",
                                "OFFICER_07",
                                "Suspected mule ring, STR filed. Needs origin provenance & accomplice UTR-MR-K1.",
                                json.dumps(mr_utrs),
                                json.dumps(approvals_list),
                                "READY",
                                None,
                                now_ms - 25 * 60_000,
                            )
                        )

                if sr:
                    sr_utrs = sorted(
                        {
                            u
                            for k, u in sr.get("utr_ids", {}).items()
                            if u and k.startswith("leg_")
                        }
                    )
                    if sr_utrs:
                        t1 = self._approvals.issue_approval(
                            "BANK_FRAUD_OFFICER", "CASE-2038", sr_utrs
                        )
                        approvals_list = [
                            {
                                **t1,
                                "approved_at_ms": now_ms - 9 * 60_000,
                                "key_fingerprint": t1["signature"][-4:].upper(),
                            }
                        ]
                        seed_rows.append(
                            (
                                "BG-0096",
                                "CASE-2038",
                                "Split & Recombine",
                                "OFFICER_03",
                                "Coordinated 4-leg smurfing pattern; awaiting 2nd keyholder to reveal mule home branches.",
                                json.dumps(sr_utrs),
                                json.dumps(approvals_list),
                                "PENDING",
                                None,
                                now_ms - 14 * 60_000,
                            )
                        )

                if seed_rows:
                    with self._conn:
                        self._conn.executemany(
                            """
                            INSERT INTO break_glass_requests (
                                request_id, case_id, title, requested_by, reason,
                                utr_ids_json, approvals_json, status,
                                released_results_json, created_at_ms
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            seed_rows,
                        )

    @staticmethod
    def _row_to_case(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "case_id": row[0],
            "scenario_key": row[1],
            "title": row[2],
            "typology": row[3],
            "risk": row[4],
            "exposure_paise": int(row[5]),
            "owner": row[6],
            "status": row[7],
            "sla_minutes": int(row[8]),
            "suspect_hash": row[9],
            "anchor_time_ms": int(row[10]),
            "anchor_amount_paise": int(row[11]),
            "notes": row[12],
            "created_at_ms": int(row[13]),
        }

    @staticmethod
    def _row_to_bg_request(row: tuple[Any, ...]) -> dict[str, Any]:
        utr_ids = json.loads(row[5])
        approvals = json.loads(row[6])
        released_results = json.loads(row[8]) if row[8] else None
        return {
            "request_id": row[0],
            "case_id": row[1],
            "title": row[2],
            "requested_by": row[3],
            "reason": row[4],
            "utr_ids": utr_ids,
            "approvals": approvals,
            "approval_count": len(approvals),
            "threshold": 2,
            "total_keyholders": 3,
            "status": row[7],
            "released_results": released_results,
            "created_at_ms": int(row[9]),
        }

    def list_cases(
        self,
        *,
        search: str | None = None,
        risk: str | None = None,
        typology: str | None = None,
        owner: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    case_id, scenario_key, title, typology, risk,
                    exposure_paise, owner, status, sla_minutes,
                    suspect_hash, anchor_time_ms, anchor_amount_paise,
                    notes, created_at_ms
                FROM workbench_cases
                ORDER BY
                    CASE risk
                        WHEN 'CRITICAL' THEN 1
                        WHEN 'HIGH' THEN 2
                        WHEN 'MEDIUM' THEN 3
                        ELSE 4
                    END,
                    sla_minutes ASC,
                    case_id DESC
                """
            ).fetchall()

        cases = [self._row_to_case(r) for r in rows]
        if risk and risk.upper() != "ALL":
            cases = [c for c in cases if c["risk"].upper() == risk.upper()]
        if typology and typology.upper() != "ALL":
            cases = [c for c in cases if c["typology"].lower() == typology.lower()]
        if owner and owner.upper() != "ALL":
            cases = [c for c in cases if c["owner"].lower() == owner.lower()]
        if search:
            q = search.strip().lower()
            cases = [
                c
                for c in cases
                if q in c["case_id"].lower()
                or q in c["title"].lower()
                or q in c["typology"].lower()
                or q in c["suspect_hash"].lower()
                or q in c["owner"].lower()
                or q in c["notes"].lower()
            ]
        return cases

    def get_case(self, case_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    case_id, scenario_key, title, typology, risk,
                    exposure_paise, owner, status, sla_minutes,
                    suspect_hash, anchor_time_ms, anchor_amount_paise,
                    notes, created_at_ms
                FROM workbench_cases
                WHERE case_id = ?
                """,
                (case_id,),
            ).fetchone()
        return self._row_to_case(row) if row else None

    def create_case(self, req: CreateCaseRequest) -> dict[str, Any]:
        risk = req.risk.upper()
        if risk not in {"CRITICAL", "HIGH", "MEDIUM", "LOW"}:
            raise ValueError("risk must be one of CRITICAL, HIGH, MEDIUM, LOW")
        now_ms = int(time.time() * 1000)

        with self._lock:
            if req.case_id:
                case_id = req.case_id
            else:
                count = self._conn.execute(
                    "SELECT COUNT(*) FROM workbench_cases"
                ).fetchone()[0]
                case_id = f"CASE-{2042 + int(count)}"
                while (
                    self._conn.execute(
                        "SELECT 1 FROM workbench_cases WHERE case_id = ?", (case_id,)
                    ).fetchone()
                    is not None
                ):
                    count += 1
                    case_id = f"CASE-{2042 + int(count)}"

            anchor_amount = req.anchor_amount_paise or req.exposure_paise
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO workbench_cases (
                        case_id, scenario_key, title, typology, risk,
                        exposure_paise, owner, status, sla_minutes,
                        suspect_hash, anchor_time_ms, anchor_amount_paise,
                        notes, created_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        req.scenario_key,
                        req.title,
                        req.typology,
                        risk,
                        req.exposure_paise,
                        req.owner,
                        req.status,
                        req.sla_minutes,
                        req.suspect_hash,
                        req.anchor_time_ms,
                        anchor_amount,
                        req.notes,
                        now_ms,
                    ),
                )
        created = self.get_case(case_id)
        assert created is not None
        return created

    def update_case(self, case_id: str, req: UpdateCaseRequest) -> dict[str, Any]:
        existing = self.get_case(case_id)
        if existing is None:
            raise KeyError(f"Case {case_id!r} not found")

        new_owner = req.owner if req.owner is not None else existing["owner"]
        new_status = req.status if req.status is not None else existing["status"]
        new_risk = req.risk.upper() if req.risk is not None else existing["risk"]
        if new_risk not in {"CRITICAL", "HIGH", "MEDIUM", "LOW"}:
            raise ValueError("risk must be one of CRITICAL, HIGH, MEDIUM, LOW")
        new_notes = req.notes if req.notes is not None else existing["notes"]

        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE workbench_cases
                    SET owner = ?, status = ?, risk = ?, notes = ?
                    WHERE case_id = ?
                    """,
                    (new_owner, new_status, new_risk, new_notes, case_id),
                )
        updated = self.get_case(case_id)
        assert updated is not None
        return updated

    def list_break_glass_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    request_id, case_id, title, requested_by, reason,
                    utr_ids_json, approvals_json, status,
                    released_results_json, created_at_ms
                FROM break_glass_requests
                ORDER BY created_at_ms DESC, request_id DESC
                """
            ).fetchall()
        return [self._row_to_bg_request(r) for r in rows]

    def get_break_glass_request(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    request_id, case_id, title, requested_by, reason,
                    utr_ids_json, approvals_json, status,
                    released_results_json, created_at_ms
                FROM break_glass_requests
                WHERE request_id = ?
                """,
                (request_id,),
            ).fetchone()
        return self._row_to_bg_request(row) if row else None

    def create_break_glass_request(
        self, req: CreateBreakGlassRequest
    ) -> dict[str, Any]:
        utr_ids = sorted({u.strip() for u in req.utr_ids if u and u.strip()})
        if not utr_ids:
            raise ValueError("At least one valid UTR is required")
        now_ms = int(time.time() * 1000)

        with self._lock:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM break_glass_requests"
            ).fetchone()[0]
            next_num = 98 + int(count)
            request_id = f"BG-{next_num:04d}"
            while (
                self._conn.execute(
                    "SELECT 1 FROM break_glass_requests WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                is not None
            ):
                next_num += 1
                request_id = f"BG-{next_num:04d}"

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO break_glass_requests (
                        request_id, case_id, title, requested_by, reason,
                        utr_ids_json, approvals_json, status,
                        released_results_json, created_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, ?)
                    """,
                    (
                        request_id,
                        req.case_id,
                        req.title,
                        req.requested_by,
                        req.reason,
                        json.dumps(utr_ids),
                        json.dumps([]),
                        now_ms,
                    ),
                )
        created = self.get_break_glass_request(request_id)
        assert created is not None
        return created

    def add_approval(self, request_id: str, approver_id: str) -> dict[str, Any]:
        existing = self.get_break_glass_request(request_id)
        if existing is None:
            raise KeyError(f"Break-glass request {request_id!r} not found")
        if existing["status"] == "RELEASED":
            raise ValueError("Request has already been released")
        if approver_id == existing["requested_by"]:
            raise ApprovalAuthorizationError(
                "Requester cannot approve their own break-glass request"
            )

        approvals: list[dict[str, Any]] = list(existing["approvals"])
        if any(a["approver_id"] == approver_id for a in approvals):
            raise ApprovalAuthorizationError(
                f"Keyholder {approver_id!r} has already approved {request_id}"
            )

        token = self._approvals.issue_approval(
            approver_id, existing["case_id"], existing["utr_ids"]
        )
        approvals.append(
            {
                **token,
                "approved_at_ms": int(time.time() * 1000),
                "key_fingerprint": token["signature"][-4:].upper(),
            }
        )
        new_status = "READY" if len(approvals) >= 2 else "PENDING"

        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE break_glass_requests
                    SET approvals_json = ?, status = ?
                    WHERE request_id = ?
                    """,
                    (json.dumps(approvals), new_status, request_id),
                )
        updated = self.get_break_glass_request(request_id)
        assert updated is not None
        return updated

    def mark_released(
        self, request_id: str, released_results: list[dict[str, Any]]
    ) -> dict[str, Any]:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE break_glass_requests
                    SET status = 'RELEASED', released_results_json = ?
                    WHERE request_id = ?
                    """,
                    (json.dumps(released_results), request_id),
                )
        updated = self.get_break_glass_request(request_id)
        assert updated is not None
        return updated

    def compute_consortium_health(self) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        with self._lock:
            for bank_id in ("BANK_A", "BANK_B", "BANK_C"):
                t0 = time.perf_counter()
                acct_count = self._conn.execute(
                    "SELECT COUNT(*) FROM bank_accounts WHERE bank_id = ?", (bank_id,)
                ).fetchone()[0]
                edge_count = self._conn.execute(
                    "SELECT COUNT(*) FROM transaction_edges WHERE origin_bank_id = ?",
                    (bank_id,),
                ).fetchone()[0]
                latency_ms = max(1, round((time.perf_counter() - t0) * 1000, 1))
                nodes.append(
                    {
                        "node": bank_id,
                        "status": "ONLINE",
                        "last_sync": "Just now",
                        "latency_ms": latency_ms,
                        "accounts": int(acct_count),
                        "transactions": int(edge_count),
                    }
                )
        return nodes

    def compute_overview(
        self, trace_latencies_ms: list[float], switch_mode: str
    ) -> dict[str, Any]:
        cases = self.list_cases()
        requests = self.list_break_glass_requests()

        open_cases = [c for c in cases if c["status"] != "Closed"]
        critical_high = [c for c in open_cases if c["risk"] in {"CRITICAL", "HIGH"}]
        sla_urgent = [c for c in open_cases if c["sla_minutes"] <= 60]

        median_trace_ms = (
            round(statistics.median(trace_latencies_ms), 1)
            if trace_latencies_ms
            else 18.4
        )

        # Group typologies matching the Command Center breakdown
        buckets: dict[str, int] = {
            "Mule Ring": 0,
            "Split & Recombine": 0,
            "Round-Trip Cycle": 0,
            "Supernode Refund": 0,
            "Other": 0,
        }
        for c in open_cases:
            typ = c["typology"]
            if typ in buckets:
                buckets[typ] += 1
            else:
                buckets["Other"] += 1

        max_bucket = max(buckets.values()) if buckets else 1
        typology_breakdown = [
            {
                "typology": name,
                "count": count,
                "ratio": round(count / max(max_bucket, 1), 3),
            }
            for name, count in buckets.items()
        ]

        # Build Needs Your Attention list from live requests & high-risk cases
        attention: list[dict[str, Any]] = []
        pending_by_case = {
            r["case_id"]: r for r in requests if r["status"] != "RELEASED"
        }
        for c in open_cases:
            cid = c["case_id"]
            if cid in pending_by_case:
                req = pending_by_case[cid]
                subtitle = (
                    f"Break-glass {req['request_id']} ready ({req['approval_count']} of 3 signed)"
                    if req["status"] == "READY"
                    else f"Break-glass {req['request_id']} awaiting keyholders ({req['approval_count']} of 3)"
                )
                attention.append(
                    {
                        "case_id": cid,
                        "title": c["title"],
                        "subtitle": subtitle,
                        "badge": "CRITICAL" if c["risk"] == "CRITICAL" else "DUE SOON",
                        "badge_tone": "critical" if c["risk"] == "CRITICAL" else "warning",
                        "target_route": "/approvals",
                        "scenario_key": c["scenario_key"],
                    }
                )
            elif c["sla_minutes"] <= 60:
                attention.append(
                    {
                        "case_id": cid,
                        "title": c["title"],
                        "subtitle": f"SLA in {c['sla_minutes']} min",
                        "badge": "DUE SOON",
                        "badge_tone": "warning",
                        "target_route": f"/investigation?case={cid}",
                        "scenario_key": c["scenario_key"],
                    }
                )
            elif c["status"].lower() == "new lead" or c["risk"] == "HIGH":
                attention.append(
                    {
                        "case_id": cid,
                        "title": c["title"],
                        "subtitle": c["notes"][:70] if c["notes"] else "High-risk lead ready for trace",
                        "badge": "NEW LEAD",
                        "badge_tone": "info",
                        "target_route": f"/investigation?case={cid}",
                        "scenario_key": c["scenario_key"],
                    }
                )
            if len(attention) >= 4:
                break

        return {
            "kpis": {
                "open_cases": len(open_cases),
                "critical_high": len(critical_high),
                "median_trace_ms": median_trace_ms,
                "sla_urgent_count": len(sla_urgent),
                "pending_approvals": sum(
                    1 for r in requests if r["status"] != "RELEASED"
                ),
            },
            "switch_mode": switch_mode,
            "typology_breakdown": typology_breakdown,
            "attention_items": attention,
            "consortium_nodes": self.compute_consortium_health(),
        }


def create_workbench_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["Workbench"])

    @router.get("/workbench/overview")
    def get_workbench_overview(request: Request):
        st = request.app.state
        return st.workbench.compute_overview(
            trace_latencies_ms=st.trace_latencies_ms,
            switch_mode=st.switch.mode,
        )

    @router.get("/cases")
    def list_cases(
        request: Request,
        search: str | None = None,
        risk: str | None = None,
        typology: str | None = None,
        owner: str | None = None,
    ):
        cases = request.app.state.workbench.list_cases(
            search=search, risk=risk, typology=typology, owner=owner
        )
        return {"count": len(cases), "cases": cases}

    @router.post("/cases")
    def create_case(req: CreateCaseRequest, request: Request):
        try:
            case = request.app.state.workbench.create_case(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409, detail=f"Case {req.case_id!r} already exists"
            )
        return case

    @router.patch("/cases/{case_id}")
    def update_case(case_id: str, req: UpdateCaseRequest, request: Request):
        try:
            return request.app.state.workbench.update_case(case_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.get("/approvals/requests")
    def list_approval_requests(request: Request):
        st = request.app.state
        items = st.workbench.list_break_glass_requests()
        return {
            "count": len(items),
            "valid_keyholders": list(st.approvals.valid_approvers),
            "requests": items,
        }

    @router.post("/approvals/requests")
    def create_approval_request(req: CreateBreakGlassRequest, request: Request):
        st = request.app.state
        try:
            created = st.workbench.create_break_glass_request(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        st.audit_log.log_event(
            actor_id=req.requested_by,
            action="BREAK_GLASS_REQUESTED",
            target_id=created["request_id"],
            case_id=req.case_id,
            reason=f"{req.reason} [utrs={','.join(created['utr_ids'])}]",
        )
        return created

    @router.post("/approvals/requests/{request_id}/approve")
    def approve_break_glass_request(
        request_id: str, req: ApproveBreakGlassRequest, request: Request
    ):
        st = request.app.state
        try:
            updated = st.workbench.add_approval(request_id, req.approver_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ApprovalAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        st.audit_log.log_event(
            actor_id=req.approver_id,
            action="BREAK_GLASS_APPROVED",
            target_id=request_id,
            case_id=updated["case_id"],
            reason=f"Keyholder signed approval ({updated['approval_count']}/3)",
        )
        return updated

    @router.post("/approvals/requests/{request_id}/release")
    def release_break_glass_request(
        request_id: str, req: ReleaseBreakGlassRequest, request: Request
    ):
        st = request.app.state
        bg_req = st.workbench.get_break_glass_request(request_id)
        if bg_req is None:
            raise HTTPException(
                status_code=404, detail=f"Break-glass request {request_id!r} not found"
            )
        if bg_req["status"] == "RELEASED":
            return {
                "request": bg_req,
                "results": bg_req["released_results"] or [],
            }

        approval_dicts = [
            {"approver_id": a["approver_id"], "signature": a["signature"]}
            for a in bg_req["approvals"]
        ]
        utr_ids: list[str] = bg_req["utr_ids"]
        case_id: str = bg_req["case_id"]

        try:
            verified_approvers = st.approvals.verify_approvals(
                approval_dicts,
                case_id=case_id,
                utr_ids=utr_ids,
                min_required=2,
            )
        except ApprovalAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc))

        rows_by_utr: dict[str, tuple[Any, ...]] = {}
        with st.db_lock:
            placeholders = ",".join("?" for _ in utr_ids)
            rows = st.conn.execute(
                f"SELECT utr_id, from_hash, to_hash, amount_paise, origin_bank_id, encrypted_provenance "
                f"FROM transaction_edges WHERE utr_id IN ({placeholders})",
                utr_ids,
            ).fetchall()
            for r in rows:
                rows_by_utr[r[0]] = r

        results: list[dict[str, Any]] = []
        for utr_id in utr_ids:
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
                    case_id=case_id,
                    reason=f"{bg_req['reason']} [request={request_id}, approvers={','.join(verified_approvers)}]",
                )
                results.append(
                    {
                        "utr_id": utr_id,
                        "status": STRIPPED_BY_LEGACY_HUB,
                        "origin_bank_id": origin_bank_id,
                        "amount_paise": int(amount_paise),
                        "decrypted_provenance": None,
                        "audit_entry_hash": audit_entry["entry_hash"],
                        "audit_record_id": audit_entry["id"],
                    }
                )
            else:
                assert isinstance(decrypted, dict)
                st.branch_store.record_unmasked(
                    utr_id=utr_id,
                    case_id=case_id,
                    origin_bank_id=origin_bank_id,
                    amount_paise=int(amount_paise),
                    provenance=decrypted,
                )
                audit_entry = st.audit_log.log_event(
                    actor_id=req.investigator_id,
                    action="BREAK_GLASS_UNMASK",
                    target_id=utr_id,
                    case_id=case_id,
                    reason=f"{bg_req['reason']} [request={request_id}, approvers={','.join(verified_approvers)}]",
                )
                results.append(
                    {
                        "utr_id": utr_id,
                        "status": "UNMASKED",
                        "from_hash": from_hash,
                        "to_hash": to_hash,
                        "origin_bank_id": origin_bank_id,
                        "amount_paise": int(amount_paise),
                        "decrypted_provenance": decrypted,
                        "audit_entry_hash": audit_entry["entry_hash"],
                        "audit_record_id": audit_entry["id"],
                    }
                )

        updated_req = st.workbench.mark_released(request_id, results)
        # Update linked case status if it exists
        if st.workbench.get_case(case_id) is not None:
            st.workbench.update_case(
                case_id,
                UpdateCaseRequest(status="Unmasked"),
            )

        return {
            "request": updated_req,
            "verified_approvers": verified_approvers,
            "results": results,
        }

    return router
