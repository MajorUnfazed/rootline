<p align="center">
  <img src="frontend/public/logo-full.jpg" alt="Zescue" width="380" />
</p>

<h3 align="center">Privacy-Blind Cross-Bank AML Provenance & Temporal Graph Engine</h3>

<p align="center">
  Trace multi-bank mule rings in milliseconds — without exposing customer KYC.<br/>
  <strong>AES-256-GCM Provenance Envelopes · Temporal Beam Search · 2-of-3 Quorum Break-Glass · SHA-256 Audit Chain</strong>
</p>

---

## Why Zescue Exists

When fraud moves over instant payment rails (UPI / IMPS / NEFT), stolen funds hop across 3–5 banks in minutes. Legacy AML investigations break for two reasons:

1. **Clearing hubs strip origin provenance:** Once funds leave the originating institution, receiving banks only see the clearing switch — losing origin branch and initiation-point visibility.
2. **Banks cannot legally share raw customer ledgers:** Cross-bank tracing falls back to manual emails and days of delay while mule accounts cash out.

**Zescue** separates consortium graph traversal from customer identity:
- Accounts enter the shared graph as **salted HMAC-SHA256 hashes** — the graph engine never sees raw KYC.
- Each transfer carries a per-UTR **AES-256-GCM encrypted provenance envelope** (origin branch, district, initiation point, account age).
- A **temporal beam search engine** traces multi-hop chains in milliseconds across `BANK_A`, `BANK_B`, and `BANK_C`, pruning high-degree merchant supernodes and discovering **K1 hidden sibling accomplices**.
- Decrypting flagged UTRs requires **2-of-3 cryptographic quorum approvals** (`BANK_FRAUD_OFFICER`, `REGULATOR_RBI`, `CYBERCRIME_IO`), with every event appended to a **tamper-evident SHA-256 hash chain** and exportable as an **FIU-IND STR** JSON bundle.

---

## Architecture

```mermaid
flowchart LR
    SW["ClearingSwitch\n(simulator/switch.py)"] -->|"HMAC-SHA256 hashes +\nAES-256-GCM envelopes"| BG["Blind Temporal Graph\n(SQLite + graph_engine/)"]
    SW -->|"Private KYC isolated"| PB["Private Bank Vaults\n(bank_accounts)"]
    BG -->|"Reverse · Forward ·\nBridge · Campaign"| API["FastAPI Backend\n(Backend/main.py)"]
    API -->|"2-of-3 Quorum Unmask"| CV["Crypto Vault\n(Backend/crypto_vault.py)"]
    CV -->|"Append-only hash chain"| AL["SHA-256 Audit Log\n(Backend/audit_log.py)"]
    API <--> UI["React + React Flow Workbench\n(frontend/)"]
```

## Project Layout

| Directory | Responsibility |
| --- | --- |
| `simulator/` | 3-bank private ledger (`bank_store.py`), `ClearingSwitch` supporting `PROVENANCE` vs. `LEGACY` mode (`switch.py`), and deterministic 15,675-edge demo seeder (`seeder.py`). |
| `graph_engine/` | Temporal beam search (`traversal.py`), forward contagion & meet-in-the-middle bridge (`forward.py`), multi-suspect campaign fusion (`campaign.py`), flow attribution (`flow.py`), and scoring (`scoring.py`). |
| `Backend/` | FastAPI service (`main.py`), AES-256-GCM vault & 2-of-3 approval registry (`crypto_vault.py`), thread-safe SHA-256 audit log (`audit_log.py`), K1 sibling & hot-branch analytics (`analytics.py`), and case/approval workbench store (`workbench.py`). |
| `frontend/` | React + TypeScript + Tailwind + React Flow web app: Product Landing Page (`/`), Command Center (`/app`), Cases (`/cases`), Investigation Workspace (`/investigation`), Break-Glass Approvals (`/approvals`), Audit & Access (`/audit`), and an interactive 4-step Guided Demo Tour. |
| `benchmarks/` | Naive reverse BFS vs. temporal beam search comparison, ablation studies, and IBM AML evaluation scripts. |
| `tests/` | Unit, adversarial, simulator, phase-2 graph, backend crypto/audit, and workbench E2E test suites. |

---

## Quickstart (Local Development)

### 1. Start the FastAPI Backend
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e .
uvicorn Backend.main:app --reload
```
The API seeds a deterministic 3-bank demo ledger (`15,675` edges across 6 fraud scenarios) automatically on first boot at `http://127.0.0.1:8000`.

### 2. Start the Frontend Workbench
```bash
cd frontend
npm install
npm run dev
```
Open `http://127.0.0.1:5173` — click **Start 60-Second Guided Demo** on the landing page to walk through a live 4-hop mule ring trace, Provenance vs. Legacy mode, 2-of-3 Break-Glass unmasking, and SHA-256 audit chain verification.

---

## Tests & Benchmarks

```bash
# Run full automated backend, crypto, graph engine, and workbench test suite
pytest -v

# Run naive BFS vs. temporal beam search benchmark (50,000+ edges)
python benchmarks/run_benchmark.py
```

---

## Deployment

Configured for single-project **Vercel Services** deployment via [`vercel.json`](vercel.json), routing `/api/v1/*` and `/health` to the FastAPI backend (`Backend.main:app`) and serving the Vite React frontend on `/(.*)`.
