# Zescue — LinkedIn Launch Kit

Everything you need to publish, demo, and verify your LinkedIn post once deployed to Vercel.

---

## 1. Pre-Publish Checklist (5 Minutes)

- [ ] **Deploy latest `main` to Vercel** and open the live URL in an incognito window.
- [ ] **Set your production URL in `frontend/index.html`** (recommended): once your Vercel URL or custom domain is live (e.g. `https://zescue.vercel.app`), update `og:image` and `twitter:image` from `/og-image.png` to `https://<your-domain>/og-image.png` and add `<meta property="og:url" content="https://<your-domain>/" />` — LinkedIn's crawler requires absolute URLs to render preview cards reliably.
- [ ] **Verify the LinkedIn preview card** using [LinkedIn Post Inspector](https://www.linkedin.com/post-inspector/) — paste your live URL and confirm the `1200×630` Zescue Open Graph banner + title + description appear cleanly.
- [ ] **Warm up the serverless backend** once before posting (hit `/health` or open `/investigation?case=CASE-2041`) so the first wave of visitors gets instant traces.
- [ ] **Test mobile view** on your phone (Landing Page hero, scenario cards, and Guided Demo CTA).

---

## 2. 45-Second Demo Video Script (Highest LinkedIn Engagement)

Native 40–50 second screen recordings outperform link-only posts on LinkedIn by 3–5×. Record at 1080p (clean browser window, 100% zoom, no bookmarks bar) and drop the live link in the post body or first comment:

| Timestamp | On-Screen Action | Visual Payoff |
| --- | --- | --- |
| **0:00 – 0:07** | Open Landing Page (`/`). Hover/click **"Preview 2-of-3 Unmask"** on the hero card, then click **"Start 60-Second Guided Demo"**. | Instant fintech polish + immediate transition into a real app. |
| **0:07 – 0:18** | On `/investigation?case=CASE-2041&tour=1`, zoom/pan the live 4-hop React Flow graph across `BANK_A → BANK_B → BANK_C`. Point to **Trace Latency (ms)**, **Path Confidence**, and the **Hidden Sibling Accomplices (K1)** card. | Shows sub-second graph traversal over hashed accounts with zero raw KYC. |
| **0:18 – 0:26** | Click **PROVENANCE MODE · ACTIVE** pill in the top bar so viewers see the `PROVENANCE (AES-256-GCM)` vs. `LEGACY (Hub Strips Metadata)` switch. | Explains the core interbank protocol innovation visually. |
| **0:26 – 0:36** | In the **Break-Glass Panel**, uncheck one keyholder (only 1 of 3) and click Execute → **cryptographically rejected**. Re-select a 2nd keyholder (`BANK_FRAUD_OFFICER` + `REGULATOR_RBI`) and click Execute → **origin branch `BANKA-BR042` decrypts live** on the graph and UTR table! | The "oh damn, this is real" moment. |
| **0:36 – 0:45** | Click **"Next: Verify SHA-256 Audit"** → `/audit` page shows the freshly logged unmask event. Click **Verify Chain** (green intact badge). | Completes the end-to-end compliance & cryptographic story. |

---

## 3. LinkedIn Post Drafts

### Option A — Builder / Technical Hook (Best for Fintech Engineers, Founders & Cyber Teams)

> Fraud money hops across 3–5 banks over UPI & IMPS in under 15 minutes.
>
> AML investigations still take days — because clearing hubs strip origin metadata after Hop 1, and banks can't legally share raw KYC ledgers with each other.
>
> So we built **Zescue** — a live 3-bank, privacy-blind AML provenance & temporal graph engine you can actually try in your browser.
>
> How it works in real time:
> 1. **Privacy-blind ingestion:** Every account enters the consortium graph as a salted HMAC-SHA256 hash. Each UTR's origin branch is sealed inside an AES-256-GCM provenance envelope.
> 2. **Sub-second temporal beam search:** Traces 4–5 hop mule rings across `BANK_A → BANK_B → BANK_C`, prunes 750+ degree merchant supernodes so graphs don't explode, and surfaces hidden K1 sibling accomplices.
> 3. **2-of-3 quorum break-glass:** No bank or analyst can unilaterally unmask an account. Decrypting flagged UTRs requires cryptographic approvals from 2 of 3 independent keyholders (Bank Fraud Officer, Regulator, Cybercrime IO).
> 4. **Tamper-evident SHA-256 audit chain:** Every mode toggle and unmask event is hash-chained and exportable as an FIU-IND STR bundle.
>
> We built a 60-second interactive guided demo on top of the live FastAPI engine — try rejecting a 1-of-3 unmask, passing a 2-of-3 quorum, and verifying the audit chain yourself:
>
> Live Sandbox: `<YOUR_VERCEL_URL>`
> GitHub: `https://github.com/MajorUnfazed/rootline`
>
> Would love feedback from anyone working on fraud, payments, or financial crime infrastructure!
>
> `#FinTech #AML #CyberSecurity #GraphAlgorithms #Cryptography #Payments #FraudDetection #BuildInPublic`

---

### Option B — Fintech Problem-First Hook (Shorter, Punchier)

> Why do cross-bank mule rings still outrun instant payment rails?
>
> Not because banks lack data — because the moment stolen funds cross an interbank clearing hub, origin provenance gets stripped and compliance silos kick in.
>
> We spent the last few weeks building **Zescue** to test a different architecture:
> - Trace cross-bank mule chains in milliseconds over a **privacy-blind hashed graph** (zero raw KYC shared)
> - Preserve origin branch provenance inside per-UTR **AES-256-GCM envelopes**
> - Gate unmasking behind a **2-of-3 cryptographic break-glass quorum** with a verifiable **SHA-256 audit log**
>
> The whole 3-bank sandbox (15,675+ seeded transactions, 4 live fraud scenarios, and a 60-second interactive walkthrough) is live — try breaking it here:
>
> Live Demo: `<YOUR_VERCEL_URL>`
> Repo: `https://github.com/MajorUnfazed/rootline`
>
> `#FinTech #Payments #FinancialCrime #AML #InfoSec #Engineering`
