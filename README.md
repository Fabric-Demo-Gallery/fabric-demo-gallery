# Fabric Demo Gallery

One-click deployable industry demos for Microsoft Fabric. Browse industry-specific scenarios, sign in with Microsoft Entra, and deploy a complete Fabric environment into your own tenant in minutes — workspace, lakehouse, notebooks, semantic models, Power BI reports, and more, depending on the scenario you pick.

**Live site:** [https://www.fabricdemogallery.com](https://www.fabricdemogallery.com)

![One-click deploy: pick a demo, click Deploy, get a full Fabric workspace with data, notebooks, and reports](docs/media/readme.gif)

## Demos

Twelve industries are available, each with a ready-to-deploy **Standard** demo plus a set of **Custom** deployment scenarios:

| Industry group | Examples |
|----------------|----------|
| Manufacturing, Retail, Energy & Utilities | Quality control, sales & inventory, smart-grid monitoring |
| Financial Services, Healthcare, Technology | Risk & fraud, patient & care quality, SaaS product analytics |
| Transportation, Construction, Professional Services | Fleet & route, project cost, utilisation & margin |
| Media, Education, Hospitality | Subscriber & content, student outcomes, guest experience |

### Deployment scenarios

Every industry can be deployed as a **Standard** medallion demo, or via a **Custom** scenario:

- **Real-Time Intelligence** — Eventhouse + Eventstream for live data ingestion, KQL analytics, a Real-Time Dashboard, and an Activator for threshold-based alerts. You can even replay sample events into the Eventstream live from the site.
- **AI & Machine Learning** — feature engineering, SynapseML LightGBM training, evaluation, and batch scoring with risk rankings
- **External Database Integration (Mirroring)** — provisions an Azure SQL Database (Microsoft Entra-only auth), seeds it with operational data, and mirrors it live into Fabric OneLake (zero-ETL)
- **Data Virtualization & Batch Analytics (Shortcuts)** — provisions ADLS Gen2, connects external data in place via Fabric Shortcuts, then processes Bronze → Silver → Gold
- **Fabric IQ** — builds a semantic ontology over the industry's data spanning a Lakehouse and an Eventhouse, binds it to real tables, and exposes it through a Fabric Data Agent for natural-language analytics over business entities and relationships
- **Fabric & Foundry AI Agent** — deploys a Fabric data foundation, publishes a Fabric data agent over it, then provisions a Microsoft Foundry agent grounded on that data (preview; provisions billable Azure Foundry + AI Search resources in your subscription)

### AI Agents

Industries can also offer an **AI agent pack**: Microsoft Foundry agents grounded on the industry's demo data, deployed into your Azure subscription. No Fabric capacity is needed. Manufacturing ships four:

- **Maintenance Assistant**: File Search over alarm codes, sensor limits, the PM plan and lockout/tagout, Code Interpreter over machine history, and work orders in a simulated maintenance system
- **Quality Root-Cause Analyst**: Python analysis with charts over batches, equipment and sensor data, and quality holds in the maintenance system
- **Shift Handover Reporter**: a structured handover with output vs. plan, failures, machine watch list and the open work orders and holds
- **Visual Inspection Assistant**: vision over part photos and drawings, grounded on the inspection standard

One deploy (about 3-5 minutes) creates a dedicated resource group with a Foundry account, project and model, the agents, and around them: the simulated maintenance system the agents call through an OpenAPI tool, an Azure Logic Apps incident workflow that chains the agents from a defect spike to the shift handover and stops for your approval, and Application Insights tracing. The gallery page then runs incidents, shows the maintenance board and runs Foundry evaluations; you can also chat with each agent in Foundry. See [demos/_agents/README.md](demos/_agents/README.md).

## Features

- **One-click deployment** — Select an industry and scenario, pick your capacity, click Deploy
- **Live progress streaming** — Real-time SSE updates as each Fabric item is provisioned
- **12 industries + 6 custom scenarios** — Standard medallion demos plus RTI, AI/ML, Mirroring, Shortcuts, Fabric IQ, and Foundry AI Agent
- **Secure mirroring** — Azure SQL with Microsoft Entra-only auth and a secret-less Fabric Workspace Identity
- **Auto-teardown on failure** — A failed deploy best-effort removes the workspace and any Azure SQL server it created, so nothing is left orphaned
- **Capacity pre-flight** — Fails fast with a clear message if the target Fabric capacity is paused
- **Stop button** — Cancel a deployment mid-flight
- **Workspace cleanup** — One-click delete of a deployed workspace (and its Azure SQL server, for mirroring)
- **Multi-tenant auth** — Works across Microsoft Entra tenants with MSAL redirect login
- **Custom client ID support** — Users from restricted tenants can use `?clientId=THEIR_APP_ID` to bring their own app registration
- **Fabby AI guide** — A signed-in chat assistant for choosing demos, navigating the gallery, and understanding errors. Error-help buttons prepare editable drafts; nothing is sent until you click Send.

## How it works

1. **Sign in with Microsoft Entra.** The site is a static Next.js app using MSAL in the browser. Sign-in and all consent happen against your own tenant; some organizations require a one-time admin approval. A non-dismissible ribbon below the navigation stays visible while signed out, explains Global Administrator consent, and offers expandable approval steps. It disappears after sign-in. `?clientId=` lets you bring your own app registration instead.
2. **Your tokens, your tenant.** When you click Deploy, the browser acquires delegated Microsoft Entra tokens (Fabric, OneLake, and, for Azure scenarios, ARM) and passes them to the backend for the duration of the deployment. The backend orchestrates Fabric REST API calls with your identity. Tokens are held in memory for the running job only and are never stored.
3. **Watch it build.** The backend streams every provisioning step back to the page over SSE: workspace, lakehouse, data upload, notebooks, semantic model, report, and scenario-specific items. A typical Standard demo lands in about 5 to 10 minutes.
4. **Everything lands in YOUR tenant.** The result is a normal Fabric workspace on your capacity, fully yours to open, modify, present, or delete. The Monitoring page tracks your deployments and offers one-click cleanup, which also removes any Azure resources a scenario created.

### What it needs

- A Microsoft Entra account and a Microsoft Fabric capacity you can assign workspaces to (any paid F-SKU or a Fabric trial)
- Permission to create Fabric items (tenant setting "Users can create Fabric items")
- For the Azure-provisioning scenarios (Mirroring, Shortcuts, Foundry AI Agent): an Azure subscription where you can create resources
- For the AI agent packs: an Azure subscription where you are Owner (or Contributor + User Access Administrator), with Foundry model quota in the chosen region
- Cost awareness: deployed items consume capacity units on your Fabric capacity, and the Azure scenarios create billable resources (Azure SQL DB, ADLS Gen2, or Foundry + AI Search). Delete the workspace from the Monitoring page when you are done; the cleanup removes the Azure resources too. AI agent packs are pay-per-use (tokens, Code Interpreter sessions, a few MB of File Search storage, Logic Apps Consumption actions, table storage and Application Insights ingestion); Monitoring's Delete removes their resource group.

## Screenshots

| | |
|---|---|
| ![Gallery home with 12 industries](docs/media/home.png) | ![Custom scenario picker](docs/media/scenario-picker.png) |
| ![Deployment complete next to the resulting Fabric workspace](docs/media/deploy-complete.png) | ![Live events streaming into the deployed Eventhouse](docs/media/eventhouse-live.png) |

## Architecture

```
┌─────────────────────────────────────┐
│  Next.js Frontend (Static Export)   │
│  Azure Static Web Apps              │
│  - Demo gallery with Fluent UI      │
│  - MSAL auth (redirect + popup)     │
│  - SSE deployment progress          │
│  - Fabric capacity picker (direct)  │
└──────────────┬──────────────────────┘
               │ REST + SSE
┌──────────────▼──────────────────────┐
│  FastAPI Backend                    │
│  Azure App Service (Python 3.12)    │
│  - Fabric REST API client           │
│  - Deployment orchestrator          │
│  - Rate limiting (slowapi)          │
│  - Input validation                 │
└──────────────┬──────────────────────┘
               │ Fabric REST APIs + OneLake DFS + ARM
┌──────────────▼──────────────────────┐
│  Microsoft Fabric Tenant            │
│  - Workspace + Capacity             │
│  - Lakehouse + sample CSV data      │
│  - Eventhouse + KQL Database        │
│  - Notebooks (PySpark)              │
│  - Semantic Model (Direct Lake)     │
│  - Power BI Report (PBIR-Legacy)    │
│  - Real-Time Dashboard (KQL)        │
│  - Data Pipeline (scheduled)        │
│  - Mirrored Database (zero-ETL)     │
└──────────────┬──────────────────────┘
               │ (mirroring scenario)
┌──────────────▼──────────────────────┐
│  Azure (via ARM)                    │
│  - Azure SQL Database (Entra-only)  │
│  - Workspace Identity auth          │
│  - ADLS Gen2 (shortcuts scenario)   │
│  - Foundry + AI Search (AI agent)   │
└─────────────────────────────────────┘
```

## Prerequisites

- Microsoft Entra (Azure AD) account with access to a Microsoft Fabric capacity (F2+ or Trial)
- Python 3.11+
- Node.js 18+

## Quick Start

### Backend
```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # Fill in Azure AD app registration values
uvicorn app.main:app --reload --port 8000
```

### Frontend
```bash
cd frontend
npm install
cp .env.example .env.local  # Fill in backend URL and Azure AD client ID
npm run dev
```

Visit `http://localhost:3000` to browse demos.

## Azure Deployment

### Fabby configuration

Fabby uses the existing FastAPI backend, not a browser-side model key or a separate
hosted agent. Set these **backend-only** environment variables (also documented in
[`backend/.env.example`](backend/.env.example)):

```dotenv
FABBY_AZURE_OPENAI_ENDPOINT=https://trial47474-resource.openai.azure.com/
FABBY_AZURE_OPENAI_DEPLOYMENT=gpt-5
FABBY_REASONING_EFFORT=minimal
FABBY_ENABLED=true
# Only for a user-assigned managed identity:
# FABBY_MANAGED_IDENTITY_CLIENT_ID=<managed-identity-client-id>
```

The selected Foundry resource disables API-key authentication. In Azure, enable a
managed identity on the backend App Service and grant it **Cognitive Services OpenAI
User** on the model resource, following the
[Azure OpenAI managed identity guidance](https://learn.microsoft.com/azure/ai-foundry/openai/how-to/managed-identity).
For local development, sign in with Azure CLI using an identity that has model
access. The model call uses the backend identity, never the user's Fabric token.
No new model deployment is required; usage is billed to the configured resource.
Without configuration or permission, the chat shows an explicit service error.
`FABBY_REASONING_EFFORT` is optional; leave it empty for deployments that do not
support reasoning parameters. The selected GPT-5 deployment supports `minimal`.
Its existing throughput allocation is more suitable for grounded chat than the
resource's small GPT-4.1 trial deployment; model-level throttling is still possible.

Fabby is guidance-only: it cannot deploy, delete, execute commands, or inspect a
user's tenant. It is grounded in the gallery's demo/scenario catalog and workflow
guidance. Answers may be wrong; verify recommendations before acting. Gallery
links are allowlisted rather than trusting arbitrary model-generated destinations.
Fabby's original folded-ribbon/chat logo is shared by the launcher, chat header,
and error-help buttons. A persistent **GitHub Issues** link opens the public
[gallery issue tracker](https://github.com/Fabric-Demo-Gallery/fabric-demo-gallery/issues)
in a new tab, including when the AI service is unavailable. Fabby refers unresolved
gallery problems there with guidance to search existing issues and provide sanitized
reproduction steps. No chat or error details are prefilled or sent to GitHub.
The exact Issues URL is the only external destination allowed in Fabby's replies.
The chat includes guided starting points, current-page context, a wider desktop
reading mode, formatted answers with safe links, and copy-reply controls. Its
composer grows with your message; Enter sends and Shift+Enter adds a line.
Privacy details are available from the footer without crowding the conversation.
Starting a new chat clears the current transcript and draft.

Chat is shown only after sign-in and is kept in browser memory (not local storage).
Clear, refresh, or sign out to discard it. Each request includes the current page
path, the new message and up to five recent exchanges (older exchanges are omitted
as needed to fit the 12,000-character / 32 KiB request limits). The gallery does not persist
chat transcripts; messages are processed by the configured Azure AI service under
that service's data-handling policies. Error buttons redact common credentials and
identifiers and prepare an editable draft, but redaction is best-effort: review
drafts and never submit secrets or personal data. No automatic log collection is
performed. The backend validates authentication, bounds input/output, redacts
common sensitive values, and rate-limits chat requests.

**Fabby production controls:** Each verified delegated Entra tenant/user pair is
limited to **10 messages per rolling minute and 60 per rolling hour**, using a
process-safe limiter on the single App Service instance (not by proxy IP).
Invalid auth/body requests and concurrency rejections do not spend quota; accepted
attempts do, including model errors/timeouts. Rate-limit rejections return safe
429 responses with `Retry-After`; storage failures fail closed with 503.
SQLite stores only SHA-256 tenant/user hashes and timestamps, purging attempts
older than one hour on requests, in
`tempfile.gettempdir()/fabric-demo-gallery/fabby-limits.sqlite3`.
`FABBY_RATE_LIMIT_PATH` optionally overrides this with an absolute **local
ephemeral** path; never use Azure `/home`, SMB, or another network/shared mount.
This is **instance-local**: ephemeral disk recreation resets quotas, and scale-out
requires a distributed limiter. It is not a dollar budget or a global spending cap.
The supported single worker admits at most two concurrent chat operations with
immediate 503 rejection when busy. Set the backend App Service
app setting `FABBY_ENABLED=false` to disable new model calls (503); it defaults to
true and app-setting changes restart the workers. Schedule configuration changes
and releases only when no gallery deployments are running, since a worker restart
can interrupt them. The 40-second overall deadline
includes upload, authentication, credentials, and model processing, ahead of the
browser's 45-second timeout; upload alone retains its 10-second limit.
Cancellation/errors release capacity, and chat responses including errors use
`Cache-Control: no-store`. Cancellation cannot undo upstream work already accepted
or guarantee avoidance of its charges.

Fabby checks:

```powershell
cd frontend
npm run test:fabby
npx tsc --noEmit --incremental false
cd ..\backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_fabby*.py"
```

### Backend (App Service)
Run [`backend/startup.sh`](backend/startup.sh), which uses **one Gunicorn worker**.
Deployment jobs, cancellation tasks, and SSE subscribers are process-local;
multiple workers or instances require durable shared job coordination first.
Check the App Service startup-command setting too: an explicit `--workers 2`
there overrides the packaged startup script.

For planned maintenance, an operator can create the marker
`/home/data/deployments-paused` (`DEPLOYMENT_DRAIN_FILE` overrides it).
This blocks new deployment requests with HTTP 503 while existing jobs and their
monitoring continue. Wait for active jobs to finish before restarting or promoting
a verified artifact, then remove the marker after health checks pass. No public
endpoint can toggle this marker. A raw browser "Failed to fetch" does not prove
that a resource-creating request failed; check Monitoring before retrying.

At startup, interrupted jobs are marked failed, running steps are finalized, and
the corrected snapshot is persisted before new jobs are accepted. A recovery
failure event is emitted for Usage accounting. This does not cancel remote
Fabric work or delete its resources. Unreadable history or a failed initial
snapshot blocks new jobs rather than starting untracked deployments.

```bash
az webapp deploy --name YOUR_APP_NAME --resource-group YOUR_RG \
  --src-path backend-deploy.zip --type zip
```

### Frontend (Static Web Apps)
```bash
cd frontend
# The backend URL is baked into the static export at build time — set it explicitly
# so the deployed site points at the production API (not localhost). The build will
# fail fast if this is missing or points at localhost.
NEXT_PUBLIC_BACKEND_URL=https://fabric-demo-gallery-api.azurewebsites.net npx next build
swa deploy out --deployment-token YOUR_TOKEN --env production
```

Keep the test and production **build profiles** separate:

| Setting | Test site (`ashy-pond-0b8c15903`) | Production (`www.fabricdemogallery.com`) |
|---|---|---|
| `NEXT_PUBLIC_BACKEND_URL` | `https://fabric-demo-gallery-api-dev.azurewebsites.net` | `https://fabric-demo-gallery-api.azurewebsites.net` |
| `NEXT_PUBLIC_STATS_ENABLED` | `1` | `0` |
| `NEXT_PUBLIC_STATS_BACKEND_URL` | `https://fabric-demo-gallery-api.azurewebsites.net` | `https://fabric-demo-gallery-api.azurewebsites.net` |

The test site's Usage page reads historical **aggregate-only** production
statistics while its other API requests still use the development backend.
These flags are baked into the static export. `NEXT_PUBLIC_STATS_ENABLED=0`
disables both the navigation link **and** the `/stats/` page; it is not merely a
menu preference. After a test-site release, verify the Usage navigation link,
the rendered **Usage dashboard** heading, and loaded historical counts in a
browser. HTTP 200 alone is insufficient because the custom 404 response can
also return that status. Do not embed private-detail credentials in a public
frontend build.

### Authentication callback and notebook checks

MSAL Browser v5 popup and silent-iframe flows require its **redirect bridge**.
The registered `/auth.html` callback (and legacy `/auth-popup.html`) loads the
official bridge from the installed SDK, copied by `next.config.mjs` for both
development and static builds. Do not replace these pages with blank HTML:
otherwise completed sign-ins can still end in `timed_out`. The callbacks allow
same-origin framing only, omit COOP, and use `no-store`/`no-referrer`; the rest of
the site retains `X-Frame-Options: DENY`.
See [Microsoft's bridge setup guide](https://learn.microsoft.com/entra/msal/javascript/browser/redirect-bridge).

```powershell
cd frontend
npm run test:auth
npm run test:deployment-errors
cd ..
python tools\notebook_gate.py --all
python -m unittest discover -s tools\tests -p "test_*.py"
```

The notebook gate checks known reporting/dashboard column contracts and numeric
CSV schemas in addition to Bronze/Silver/Gold. It catches, for example, decimal
revenue text declared as Spark integers (which silently becomes null) and a
dashboard sorting on a column that Gold never produced. Dynamic expressions and
target-runtime behavior still need execution testing. Local Pandas dashboard
rendering tests use [`backend/requirements-dev.txt`](backend/requirements-dev.txt);
these are development dependencies, not extra production packages.

## Security

- CORS restricted to known frontend origins
- No `shell=True` in subprocess calls
- `az CLI` token fallback disabled in production
- Input validation on all API parameters (demo IDs, workspace names, UUIDs)
- Rate limiting: 5 deploys/hour, 10 deletes/hour per IP
- API docs (`/docs`, `/redoc`) disabled in production

## Project Structure

```
fabric-demo-gallery/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, CORS, rate limiting
│   │   ├── auth.py              # MSAL token handling
│   │   ├── deployer.py          # Deployment orchestrator (standard + mirroring)
│   │   ├── agent_packs.py       # AI agent packs (Foundry agents in the user's subscription)
│   │   ├── fabric_client.py     # Fabric REST API wrapper
│   │   ├── azure_client.py      # ARM client (Azure SQL, ADLS, storage, Foundry)
│   │   ├── report_builder.py    # Power BI report definitions
│   │   └── routers/             # API endpoints
│   └── requirements.txt
├── demos/
│   ├── <12 industry folders>/   # manufacturing-qc, retail-sales, healthcare, …
│   │   ├── manifest.json        # Standard demo definition
│   │   ├── manifest.custom.json # Offered custom scenarios
│   │   ├── mirroring.json       # Per-sector mirroring spec
│   │   ├── data/                # Sample CSVs
│   │   └── notebooks/           # Per-scenario notebooks (incl. ml/)
│   ├── _scenarios/              # Shared scenario templates + mirroring notebooks
│   └── _agents/                 # AI agent packs: instructions, knowledge documents, pack.json
├── frontend/
│   ├── src/app/                 # Next.js pages (gallery, demo detail, monitoring)
│   ├── src/lib/                 # MSAL, auth provider, error mapping
│   └── public/                  # Fabric icons, demo video, SWA config
├── tools/                       # validate_mirroring_specs.py and other helpers
├── docs/                        # Pre-demo checklist, README media
└── CONTRIBUTING.md              # Detailed contributor guide
```

## Adding a New Demo

See [CONTRIBUTING.md](CONTRIBUTING.md) for a detailed guide on adding industry demos, including notebook format requirements, semantic model patterns, and Power BI report building.

## Contributing

This project welcomes contributions and suggestions. Most contributions require you to agree to a
Contributor License Agreement (CLA) declaring that you have the right to, and actually do, grant us
the rights to use your contribution. For details, visit <https://cla.opensource.microsoft.com>.

When you submit a pull request, a CLA bot will automatically determine whether you need to provide a
CLA and decorate the PR appropriately (e.g., status check, comment). Simply follow the instructions
provided by the bot. You will only need to do this once across all repos using our CLA.

This project has adopted the [Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact [opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions or comments.

## Security

See [SECURITY.md](SECURITY.md) for how to report security vulnerabilities. Please do not report
security issues through public GitHub issues.

## License

This project is licensed under the [MIT License](LICENSE).

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft
trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/en-us/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft sponsorship.
Any use of third-party trademarks or logos are subject to those third-party's policies.
