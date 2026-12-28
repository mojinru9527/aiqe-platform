---
title: "AIQE Evaluation Agent Platform — Repository Guide"
owner: "aiqe-team"
last_reviewed: "2026-12-23"
status: "active"
expires: "2027-06-23"
tags: ["readme", "aiqe", "evaluation-agent", "quickstart", "privacy"]
related: ["CLAUDE.md", "AGENTS.md", "COMMANDS.md", "packs/README.md"]
---

# AIQE Evaluation Agent Platform

> **An open, multi-platform, multi-business AI Quality Engineering (AIQE) Evaluation Agent Platform.**
> Built for evaluating Web, API, Admin, Mobile H5, and real-device (Android Chrome / iOS Safari) applications through declarative Project Packs, risk-tiered autonomy (L0 / L1 / L2), dual-layer evaluation scoring, and evidence-backed release gates.

## Core Architecture: General Platform + Private Business Packs

Business-specific domains, API catalogs, credentials, and test suites are **strictly decoupled** from the platform source code:

- **Public Platform Core** (`test-platform-v2/`): FastAPI backend + React/TypeScript frontend + ReAct / declarative QA Agent runtime + 7-dimension Eval Set workbench + cross-end real-device verification drivers.
- **Public Demo Packs** (`packs/demo-webapp/`, `packs/demo-mobile-app/`): Sanitized RFC 2606 (`.example.test`) sample packs for out-of-the-box onboarding, local demos, and CI regression.
- **Private Business Packs** (gitignored `packs/local/<your-slug>/` or external `QA_AGENT_PACKS_DIR`): Drop your own organization's private business configuration packs outside Git; the platform automatically overlays them at runtime without touching a single line of backend code.
- **Zero-Secret Policy**: Credentials are injected strictly via `${SECRET:ENV_KEY}` handles or external secret vaults; `scripts/ci/privacy_guard.py` and `scripts/aiqe/scan_credentials.py` enforce zero leakage in CI.

## Repository Map

| Path | Module | Tech Stack | Purpose |
|------|--------|------------|---------|
| [test-platform-v2/](test-platform-v2/README.md) | AIQE Platform Core | FastAPI + React + TypeScript | Unified Eval Workbench, QA Agent Console, Business KB, RBAC, and release gates |
| [packs/](packs/README.md) | Project Packs | Declarative YAML | Public sample packs (`demo-webapp`, `demo-mobile-app`) and private overlay instructions |
| [scripts/ci/](scripts/ci/) | CI & Privacy Gates | Python / PowerShell | Privacy compliance guard, credential scanner, Alembic checks, API contract checks |
| [deploy/](deploy/CLAUDE.md) | Deployment & Release Control | Docker + Jenkins + GitHub Actions | Reproducible deployment templates and release state machine |
| [docs/](docs/) | Technical Documentation | Markdown | Architecture decisions (ADR), engineering standards, testing strategy |
| [Business knowledge guide](docs/aiqe/business-knowledge.md) | Natural-language testing | Reviewed assertions | Connect an API, verify business relationships, review corrections and replay evidence |

## Quick Start

### 1. Backend (FastAPI)

```bash
cd test-platform-v2/backend
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.lock
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend (React + Vite)

```bash
cd test-platform-v2/frontend
npm ci
npm run dev
```

Open `http://localhost:5173`. Backend OpenAPI docs are available at `/docs` and `/openapi.json`, with business APIs under `/api/v1`.

### 3. Loading Your Own Private Business Packs (Local / Self-Hosted)

Never commit proprietary domains, PRDs, API catalogs, or credentials into Git. Instead:

```powershell
# Option A: Point to an external private packs folder
$env:QA_AGENT_PACKS_DIR = "D:\private\aiqe-packs"
$env:AIQE_DEFAULT_PACK_SLUG = "your-business-pack"

# Optional runtime target overrides for specialized drivers
$env:AIQE_TARGET_WEB_URL = "https://your-test-web.internal"
$env:AIQE_TARGET_API_URL = "https://your-test-api.internal"
$env:AIQE_TARGET_ADMIN_URL = "https://your-test-admin.internal"

# Option B: Place private packs inside gitignored `packs/local/<your-slug>/`
```

## Verification & Quality Gates

| Gate | Command |
|------|---------|
| Privacy & Compliance Guard | `python scripts/ci/privacy_guard.py` |
| Backend Ruff F821 | `cd test-platform-v2/backend && ruff check app/ --select F821` |
| Backend Core Regression | `cd test-platform-v2/backend && pytest tests/test_eval_vnext*.py tests/test_qa_agent_*.py -q` |
| Frontend Typecheck & Build | `cd test-platform-v2/frontend && npx tsc -b && npx vite build` |
| Frontend Unit Tests (Node 22+) | `cd test-platform-v2/frontend && npx vitest run` |

## Security & Compliance Policy

- **No Secrets in Git**: Never commit `.env`, API keys, tokens, cookies, SSO screenshots, `.tgz` archives, or raw HAR/XHR captures.
- **Production Write Ban**: Production environments are strictly read-only (`PROD_WRITE_FORBIDDEN`) and require explicit L2 human confirmation.
- **Branch Workflow**: All changes land via feature branches + PR + required CI checks (see [AGENTS.md](AGENTS.md)).
