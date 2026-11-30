# Agent-Driven Demo Builder: Implementation Plan

Date: 2026-10-07

Status: The authoring boundary was corrected on October 7: agents generate and validate a package without accessing Fabric. Deploy uses the signed-in user's credentials, as in the existing catalog demos. Public production rollout is not approved.

## 1. Goal

Extend Fabric Demo Gallery from a catalog of predefined demos into a service that builds a customized, deployable Fabric demo from a user's description.

The user describes a business scenario, reviews and revises its architecture, approves a specific architecture version, and waits for the deployment package to be prepared and validated. Only then does a Deploy button appear. Deployment creates and configures that approved demo in the user's selected tenant and workspace.

The value is a coherent, demonstrable solution: related synthetic data, connected Fabric items, repeatable events where relevant, expected results, and a practical presenter walkthrough. Generating disconnected items or plausible-looking code is not sufficient.

## 2. Agreed Decisions

| Topic | Decision |
| --- | --- |
| First release | A user-directed chain of agents, not an RTI-only generator or a fixed-template prompt picker. |
| Primary experience | Architecture-first. Users describe outcomes and request changes; agent activity is visible but secondary. |
| Model setup | Reuse the gallery's existing Fabby model configuration and model identity. Do not switch to the Foundry Toolkit's selected project or provision a new model without approval. |
| Existing application | Extend the current FastAPI backend and Next.js/Fluent UI frontend. Preserve the existing catalog and read-only Fabby assistant. |
| Generation gate | No deployment code, notebooks, data-generator programs, or executable item artifacts are generated before architecture approval. Design descriptions and schema proposals are allowed. |
| Deployment gate | Deploy appears only for a prepared package whose required validation checks passed and whose architecture approval is still current. |
| Fabric access | Authoring agents never access a Fabric capacity or tenant. Preparation needs no Fabric validation identity or workspace. Only an explicit user deployment runs the package in Fabric. |
| Revision behavior | Route changes to the related agents and affected dependencies. Preserve unrelated decisions and artifacts. |
| Quality | Generated code must match the approved architecture, pass the required checks, and need no manual code editing in the supported deployment path. |
| Scope boundaries | Supported capabilities must be explicit. An unsupported requirement is a visible blocker, not permission to invent an API or silently substitute another architecture. |
| Authoring versus runtime | The authoring agents run as part of the gallery. Only runtime agents explicitly included in the approved demo are deployed with it. |

## 3. Non-Negotiable Rules

1. Architecture approval and permission to deploy are separate actions. Approving the design starts package generation and checks, with no Fabric tenant access or provisioning.
2. Approval belongs to an immutable architecture version, not to the conversation in general.
3. Revising the architecture invalidates its approval and makes any previous package ineligible for deployment. Previous versions remain available for history.
4. No agent may silently change the approved architecture while preparing code. A required architecture change returns the project to review.
5. The deployment endpoint enforces the same gates as the UI. Hiding a button is not an authorization control.
6. Generated code is untrusted. It must never execute inside the main API process or inherit that process's credentials.
7. Validation failures block readiness. Checks cannot be disabled, softened, or replaced with an agent's assurance to obtain a passing result.
8. A package that passed preparation checks is not yet verified in the customer's tenant. The UI distinguishes package validation from target-environment execution.
9. The supported path must handle deployment ordering, item ID binding, configuration, and data loading without manual code edits or copy-and-paste steps.
10. A running deployment remains pinned to its approved package. Later edits create another revision and cannot alter the running deployment.

## 4. User Journey

### 4.1 Describe the demo

- Accept either a few sentences or a detailed brief. Do not require the user to select a predefined industry or scenario.
- Identify the business outcome, audience, desired Fabric capabilities, data behavior, and constraints.
- Ask for clarification only when a missing detail materially changes the design or its feasibility. Make other assumptions visible.
- Use synthetic data by default. Real customer-data ingestion is not required for this release.
- Do not request credentials, connection strings, or private datasets in the prompt.

### 4.2 Review the architecture

Before presenting a proposal, review the draft and route detected contradictions back to the relevant specialists. Allow at most two internal repair rounds, then re-review the whole draft. Do not publish an inconsistent draft as ready for approval. Preserve the user's business goals and proposed components during automatic repair. If the user's explicit requirements genuinely require a choice, ask one short business-language question; do not ask users to debug generated schemas or numbers.

Lead with the business goals, expected visible results, and assumptions. Keep the architecture diagram, item definitions, dependencies, data design, and technical prerequisites in an expandable Technical design section. The diagram is backed by structured item and connection data, not just a model-generated image. Include:

- The Fabric items, their roles, and how data moves between them.
- The synthetic data design, relationships, and repeatable incidents where relevant.
- What the presenter will demonstrate and the expected observable results.
- Prerequisites, assumptions, external dependencies, and additional Azure resources.
- Cost drivers and any estimates with their assumptions. Do not invent precise prices or completion times.
- Unsupported requirements or unresolved decisions that prevent approval.

The main actions are Request revision and Approve proposal. Deploy is absent. Any disabled approval has a nearby explanation. Previously published blocked drafts offer Fix proposal, which requests agent repair through the existing revision workflow without approving or generating code.

### 4.3 Revise until approved

- Interpret the user's requested change against the current architecture.
- Identify the responsible agents and dependent components before regenerating anything.
- Run only the affected authoring stages, then check the consistency of the resulting architecture as a whole.
- Preserve unrelated work and show a concise change summary alongside the new version.
- Allow the user to remove or replace a component or optional specialist. If this leaves an unsatisfied dependency, explain it rather than generating an invalid design.
- Retain enough history to compare revisions and understand which user request caused each change.

This loop continues until the user approves. A visual workflow editor or manual agent orchestration is not required to use the product.

### 4.4 Approve and prepare

- Bind approval to the current architecture revision and its content fingerprint on the server.
- Start the builders only after that approval is recorded successfully.
- Generate the required item definitions, notebooks, queries, synthetic-data generators, configuration, and deployment package.
- Include executable acceptance checks and presenter steps tied to the demo's expected results.
- Run validation and bounded repair loops. Repairs may fix implementation defects without changing the approved design.
- If a repair requires changing the architecture, stop preparation and return to architecture review.
- Show preparation progress and blockers. Do not show Deploy while preparation is running, failed, blocked, or unverified.

### 4.5 Deploy the prepared package

- Show Deploy only after all required package checks have passed for the current approved version.
- Use the existing sign-in and consent patterns to select the target tenant, workspace, and compatible capacity. Collect required deployment parameters through the UI, not source-code edits.
- Recheck the target prerequisites and authorization before starting writes.
- One explicit click starts a deployment of the exact prepared package. The button does not start another generation run.
- Show deployment progress, created-item links, verification results, and any failures.
- Track the resources created by that deployment for scoped cleanup and safe retry decisions.

### 4.6 Change an approved or prepared design

A new architecture revision immediately revokes readiness for new deployments. The previous package is retained as history but cannot be launched under the new revision. The user must approve the revised architecture and its package must pass validation again.

Unchanged artifacts may be reused by content fingerprint and dependency version; affected artifacts must be regenerated or revalidated. Updating resources in an already-deployed demo requires its own approved change plan. Do not automatically overwrite manual changes in a user's workspace.

## 5. Agent Responsibilities

A coordinator manages the workflow. It receives the user's command, chooses the relevant specialists, manages handoffs, and reports progress. It does not replace the server's authorization or readiness rules.

| Agent or role | Before approval | After approval |
| --- | --- | --- |
| Scenario designer | Refine the brief, assumptions, demonstration story, and success criteria. | Supply the approved intent to builders; do not redefine it. |
| Architect | Select supported items, connections, and dependencies; assess feasibility. | Explain the approved design and flag any required design change for reapproval. |
| Data specialist | Propose schemas, relationships, distributions, and known incidents. | Generate seeded data programs and expected outputs. |
| Workload specialists | Review the feasibility of relevant RTI, notebook, or other supported components. | Build the corresponding executable artifacts. |
| Reviewer | Check architecture consistency and requirements coverage. | Inspect executable validation results and request targeted repairs. |
| Packager | Not active. | Assemble approved artifacts, deployment inputs, validation evidence, and presenter material. |

Each role has scoped instructions, structured inputs and outputs, and an explicit tool allowlist. Agents can use the same model deployment; a separate hosted service per agent is not required.

Use shared structured state, not a sequence of unconstrained prose handoffs. Every output identifies its producing stage, input revision, and dependencies. A stage cannot claim completion merely by returning a success sentence.

Mandatory security, integrity, and deployment checks are application controls, not removable agents. Model-based review is supplementary to executable tests.

## 6. Project State and Versioning

The implementation needs the following contracts. Names below are design concepts, not existing APIs.

| Contract | Required information |
| --- | --- |
| Demo project | Server-derived owner identity, original brief, revision history, current status, and current operation. |
| Architecture revision | Requirements, assumptions, supported capabilities, items, connections, data design, success criteria, and fingerprint. |
| Architecture approval | Approving owner, revision ID, fingerprint, and approval time. |
| Agent run | Role, authorized tools, input revisions, status, bounded attempts, usage, outputs, and checkpoint. |
| Artifact revision | Logical item ID, content, dependencies, producing run, content fingerprint, and validation status. |
| Deployment package | Architecture and artifact fingerprints, ordered operations, parameter definitions, prerequisites, tests, and cleanup ownership rules. |
| Validation evidence | Exact package fingerprint, check versions, environment and capability coverage, results, and unresolved blockers. |
| Deployment record | Approved package, target bindings, operation IDs, created resources, progress, and actual verification results. |

Suggested lifecycle:

| Current state | Event | Result |
| --- | --- | --- |
| Designing | Valid architecture produced | Awaiting approval |
| Awaiting approval | User requests a change | Designing a new revision |
| Awaiting approval | User approves the current revision | Approved |
| Approved | Preparation starts against that approval | Preparing |
| Preparing | All required checks pass | Ready to deploy |
| Preparing | Architecture must change | Awaiting approval of a new revision |
| Preparing | Checks fail or required validation is unavailable | Blocked or failed, with no Deploy button |
| Approved, preparing, or ready | User revises architecture | Designing; old approval and readiness invalidated |
| Ready to deploy | Authorized user clicks Deploy | Deploying the pinned package |
| Deploying | Target execution and required checks pass | Deployed and verified |
| Any active operation | Cancellation, timeout, or restart | Cancelled, failed, or interrupted with retained checkpoints |

Controls required around this lifecycle:

- Use atomic state transitions and revision checks. Reject stale approval requests and late worker results from superseded revisions.
- Bind each preparation attempt to an operation ID so concurrent clicks cannot create conflicting builds.
- Make deployment submission idempotent for the same request. A retry must not blindly duplicate cloud resources.
- Persist completed stages and artifacts before reporting completion to the UI.
- Resume authoring from durable checkpoints, not from a presumed surviving in-memory task.
- After an interrupted deployment, reconcile platform state before retrying a write. Never assume an interrupted request created nothing.

## 7. Code Quality and Validation

The engineering target is code that works without manual repair in the supported environment. An absolute promise of zero failures in every tenant is not defensible. Separate generated-code defects from permission, capacity, policy, quota, and service-availability failures without using that distinction to dismiss real defects.

### Required preparation gates

| Gate | Evidence required |
| --- | --- |
| Requirements and approval | The package implements the currently approved architecture and covers its success criteria. |
| Structure | Valid schemas, unique identifiers, resolved references, complete definitions, and an executable dependency order. |
| Language and API checks | Parse or compile supported code; validate item formats and operations against verified platform contracts and versions. |
| Safety | No embedded credentials, unauthorized destinations, prohibited operations, unsafe paths, or execution outside the approved sandbox. Static scans alone are not a sandbox. |
| Data correctness | Seeded generation, consistent keys and types, valid relationships, deliberate incidents, and independently checkable expected results. |
| Isolated data execution | Run the synthetic data generator twice without network access or credentials. Typed outputs must be valid and identical. Fabric-specific execution occurs only after the user deploys. |
| Packaging | Complete inputs, parameter binding, dependency ordering, validation evidence, and an immutable package fingerprint. |

Tests must be derived from the approved requirements and data design. An agent grading its own generated code is not independent evidence. Use deterministic assertions and known fixtures wherever possible.

### Validation environment boundary

- Authoring and package validation make no calls to Fabric and create no Fabric resources.
- Local, isolated execution can verify appropriate generators and libraries but cannot prove all Fabric-specific behavior.
- Preparation produces the definitions, scripts, data, and expected-result checks. It does not execute notebooks or queries in a temporary Fabric workspace.
- If a required package check or isolated data runner is unavailable, keep the package blocked. Do not treat an agent's assurance as a passing check.
- Passing package checks does not guarantee availability or permissions in the target tenant. After the user clicks Deploy, the controlled runtime uses their credentials for target preflight and post-deployment verification.
- Validation results apply only to the package and supported environment they tested. Changes to artifacts or relevant platform contracts invalidate affected evidence.

### Repair behavior

Capture actionable failure evidence, send it to the responsible builder, and rerun the failed checks plus affected dependent checks. Bound attempts, elapsed time, and model usage. On exhaustion, show the blocker and retain the work. Never loop indefinitely, weaken the test, or claim success because code was generated.

Architecture repairs happen before publication. Specialists retain scoped field ownership, and the reviewer checks the repaired draft rather than trusting a specialist's success claim. The reviewer uses at least low reasoning effort when the shared model is configured as minimal; other roles retain the configured effort. Schema-repair feedback includes actual field-length limits without exposing raw schema errors to business users. User-requested public names may remain as labels with clearly fictional statistics; private personal data and credentials remain prohibited.

The 18-call and 160,000-token limits remain in force. Routed repairs do not repeat Scenario work when Architect already owns those same fields. Specialist stages reserve calls for the remaining specialists and the final review, including during schema retries. Reviewer findings identify their affected fields, and those field owners are included even if the coordinator misses them. These controls prevent the reported 19-call schedule and repair attempts that claim to fix text owned by a different specialist; they do not waive failed reviews or guarantee that every draft converges within the limits.

Non-null patch fields replace their entire previous values. Data-design and expected-result contracts therefore require complete replacement content, preserving unaffected schemas and outcomes rather than shorthand such as "columns unchanged". The affected saved football project `9405820c-38f3-4afd-b62c-72175f771ed2` recovered locally to review/version 1 with no blockers; its final retry used five model calls and 28,058 tokens. Browser verification confirmed enabled approval and no error. It remains unapproved with no generated package or Fabric execution. The full backend suite passed 236 tests with seven integration tests skipped, and the final focused design/model checks passed. These corrections are local and have not been deployed to the hosted sites.

## 8. Implementation Architecture

### Existing foundations to reuse

| Existing area | Reuse and boundary |
| --- | --- |
| [Fabby model integration](../backend/app/fabby.py) and [settings](../backend/app/config.py) | Reuse configuration and credential handling where appropriate. The current chat parser rejects tool calls and is not the new agent runner. Preserve its read-only behavior. |
| [Fabby endpoint](../backend/app/routers/fabby.py) | Follow its verified-user, bounded-input, and per-user-limit patterns. Do not turn the existing chat endpoint into an unrestricted execution endpoint. |
| [Deployment orchestrator](../backend/app/deployer.py) | It accepts manifest overrides, but still depends on packaged demo assets and scenario-specific paths. Introduce an explicit package adapter rather than pretending arbitrary generated demos already work. |
| [Job runner](../backend/app/job_runner.py) and [job store](../backend/app/job_store.py) | Reuse deployment monitoring concepts. Add separate authoring checkpoints; the current store marks interrupted running jobs failed and does not resume their execution. |
| [Fabric client](../backend/app/fabric_client.py) and [Azure client](../backend/app/azure_client.py) | Reuse verified operations and error handling. Extend only for capabilities needed by generated packages. |
| [Frontend API client](../frontend/src/lib/api.ts) and [auth provider](../frontend/src/lib/AuthProvider.tsx) | Reuse authentication and request patterns while keeping authoring state distinct from deployment state. |
| [Notebook gate](../tools/notebook_gate.py) and [dashboard gate](../tools/dashboard_gate.py) | Reuse applicable checks after establishing their coverage. They are not proof that arbitrary generated content is correct. |

### New responsibilities

- A private authoring-project API for briefs, architecture revisions, approval, preparation, history, and progress.
- A coordinator and specialist runner with structured outputs, scoped tools, checkpoints, and cancellation.
- Durable project and artifact storage with owner isolation and concurrency control. Do not place generated projects in the public catalog directories.
- A capability registry recording supported item operations, definition formats, prerequisites, reference binding, execution tests, and cleanup behavior.
- An isolated validation worker boundary. An ordinary subprocess inheriting the web app's environment is not sufficient isolation.
- A package builder and controlled deployment adapter. The application executes allowlisted operations; it does not run an arbitrary model-authored deployment script with broad credentials.
- A Create experience using the gallery's existing design language: brief entry, architecture review, revision request, approval, preparation, and conditional deployment.

The downloadable deployment script and the one-button path must use the same validated package and operation definitions. Do not maintain two independently generated implementations of the same deployment. Environment-specific identifiers remain explicit parameters resolved by controlled code.

## 9. Safety and Operational Requirements

- Derive ownership from verified authentication. Never accept a user-supplied owner ID as authority.
- Treat prompts, retrieved content, model output, and generated artifacts as untrusted input. Enforce tool access and approval outside the model.
- Keep tenant tokens and model credentials out of prompts, packages, persisted conversations, telemetry, and downloadable files.
- Persist only the project information required for the feature. Define retention and deletion behavior before a public pilot.
- Bound model requests, output sizes, tool calls, repair attempts, concurrent runs, and per-user usage. Track usage separately from ordinary Fabby chat.
- Use explicit network and filesystem restrictions, fresh execution environments, and CPU, memory, and time limits for generated-code testing.
- Record deployment-created resources. Cleanup must target only resources owned by that deployment and require the user's confirmation.
- Do not promise transactional rollback of an entire Fabric/Azure deployment. Report partial resources and cleanup failures honestly.
- Preserve diagnostic evidence without publishing private prompts, generated customer scenarios, or raw service credentials to public analytics.
- Keep the feature disabled in production until its release gates pass and deployment is separately approved.

## 10. Implementation Milestones

These are implementation steps within one overall feature, not permission to call an incomplete workflow a finished release.

| Milestone | Work | Exit criteria |
| --- | --- | --- |
| 1. Contracts and approval gates | Define project, architecture, approval, artifact, and package contracts; implement owner isolation, revision checks, durable transitions, and readiness rules. | Tests prove that unapproved, stale, incomplete, failed, or unverified packages cannot prepare or deploy as applicable. |
| 2. Real architecture agent chain | Connect the chosen existing model setup; implement scenario, architecture, data-design, and workload-feasibility stages with structured handoffs. | New briefs produce structured architectures through real model calls; no executable artifacts or target writes occur before approval. |
| 3. Review and targeted revision UI | Add brief intake, architecture rendering, change requests, version history, approval, and agent progress. | A browser session can create, revise through the related agents, compare changes, and approve an exact version. |
| 4. Post-approval builders | Generate artifacts, seeded data programs, expected outputs, and the package only after approval; implement bounded repair and checkpoint recovery. | Supported RTI and notebook-oriented briefs produce materially different packages that remain faithful to their approved designs. |
| 5. Validation and deployment | Connect isolated data execution, package checks, controlled package deployment, target preflight, and monitoring. | Package checks pass without Fabric access before Deploy appears; one explicit click deploys the pinned package using the user's credentials and verifies results. |
| 6. Revision, cleanup, and release | Verify artifact reuse, approval invalidation, interrupted operations, scoped cleanup, regressions, and production isolation. | The acceptance scenarios below pass with recorded evidence; remaining unsupported capabilities are explicit. |

Start with the lifecycle and approval rules, then immediately connect a real architecture-generation path. Do not spend the first implementation solely building an abstract agent framework or a simulated UI.

Capability coverage should grow through verified adapters. The initial acceptance set must demonstrate both RTI and notebook-oriented requests; it must not be limited to changing industry names in existing templates. Cross-workload combinations require their own tests before being advertised as supported.

## 11. Acceptance Scenarios

1. A short prompt and a detailed prompt each produce a reviewable architecture with assumptions, items, relationships, and success criteria.
2. A supported RTI request and a materially different notebook request both complete the real workflow without manual source-code repair.
3. Before approval, no builder generates executable artifacts. Neither architecture generation nor approved preparation accesses Fabric, and direct API calls cannot bypass approval or explicit deployment.
4. A localized change reruns the responsible agents and affected dependencies while preserving unrelated outputs. A global consistency check still runs.
5. A request that removes a needed component explains the resulting dependency problem instead of silently creating a broken architecture.
6. Approval records the exact current revision. A stale browser tab cannot approve or deploy a superseded version.
7. Preparation failure leaves Deploy absent. Repair retries stay bounded and cannot disable the failing check.
8. A change during preparation invalidates the previous approval; late results from the old run cannot make the new revision ready.
9. Ready packages contain all required code, definitions, parameters, tests, and presenter material, with no secrets or unexplained manual editing steps.
10. One click creates and configures the intended items, loads the synthetic data, runs the required work, and verifies the expected outputs in the authorized target.
11. Duplicate submissions and retries do not create duplicate resources. Restart recovery distinguishes saved authoring work from uncertain cloud operations.
12. User and tenant isolation prevent access to another user's projects, packages, approvals, and deployment history.
13. Revising a prepared architecture hides Deploy until the new approval and validation complete. A running deployment remains unchanged.
14. Scoped cleanup removes only deployment-owned resources, including related Azure resources where applicable, and reports any leftovers.
15. Existing catalog deployments, read-only Fabby, authentication, and monitoring continue to work. Desktop and mobile review/deployment flows are checked in a live browser.

## 12. Decisions to Verify Before Enabling Generation

These are implementation prerequisites, not reasons to change the agreed user experience.

| Decision | Required resolution |
| --- | --- |
| Existing model capability | Verify the configured Fabby deployment's supported structured output/tool behavior, output limits, latency, and permissions. Reuse its configuration; do not assume the current chat limits suit generation. |
| Agent orchestration library | Select the smallest suitable maintained approach compatible with the backend. Prove structured handoffs and checkpoints without introducing a second application platform. |
| Durable storage | Select and test state/artifact persistence for the intended hosting and worker count. Do not assume the existing JSON job snapshot provides transactional workflow storage. |
| Validation isolation | Use an actual isolation mechanism for synthetic-data execution. No Fabric validation tenant, capacity, or identity is needed. Required package and data checks remain blockers if unavailable. |
| Capability coverage | Establish which items and combinations can be fully created, configured, tested, and cleaned up through verified APIs. Track gaps per operation, not merely per item type. |
| Budgets and retention | Set initial per-user/run limits, maximum artifact sizes, repair limits, and project retention. Measure the real model cost of representative runs. |
| Pilot targets | Obtain explicit approval for the live test tenant, capacity, workspaces, any supporting Azure resources, test costs, and cleanup scope. |

## 13. Implementation and Shipping Boundaries

- This document authorizes no cloud writes, production release, Git commit, branch creation, push, or pull-request action by itself.
- The current worktree contains substantial existing changes. Preserve them; do not reset or overwrite them while implementing this feature.
- Keep application changes focused. Do not refactor the existing deployer wholesale or weaken Fabby's current safeguards to accelerate development.
- Use existing test locations and helpers where suitable. Add tests alongside each meaningful implementation slice and run the narrow checks before expanding scope.
- Validate the complete user journey through a live run before opening or updating any PR or presenting the feature as release-ready.
- Unit tests, mocked Fabric responses, and static package checks alone are not end-to-end proof.
- Report unfinished or unavailable checks as blocked or partial. Do not describe an unverified deployment path as complete.
- Ask separately before provisioning or modifying shared infrastructure, deleting resources, or performing GitHub actions.

## 14. Reference Basis

The repository integration points above were inspected during planning. Platform references are starting points; verify the exact operation, format, and SDK version while implementing each adapter.

- [Copilot in Fabric overview](https://learn.microsoft.com/fabric/fundamentals/copilot-fabric-overview)
- [Fabric item definition overview](https://learn.microsoft.com/rest/api/fabric/articles/item-management/definitions/item-definition-overview)
- [Fabric Eventstream REST API](https://learn.microsoft.com/fabric/real-time-intelligence/event-streams/eventstream-rest-api)
- [Manage and execute Fabric notebooks with APIs](https://learn.microsoft.com/fabric/data-engineering/notebook-public-api)

## 15. First Implementation Task

Implement the server-side architecture revision and approval contracts with focused tests for ownership, stale revisions, approval invalidation, and readiness. Then connect the real architecture agent chain and its review UI. This order makes the approval boundary enforceable before any code-generation or deployment path exists.

## 16. Production Readiness Checkpoint

Updated: 2026-10-08. The user's clarified scope replaces the earlier temporary-Fabric-validation design. Architecture approval, package checks, and explicit deployment remain separate gates.

### Implemented and checked

- The local workflow includes architecture generation, targeted revisions, version-bound approval, artifact generation, validation, ZIP export, tracked deployment, and scoped cleanup.
- The latest data failure was reproduced from the saved generator: `rti_player_events` omitted the declared `value_num` field on nonnumeric events. Row validation now reports the table, row, missing columns, and extra columns without logging row values. Generated rows must include every declared key, using explicit null for inapplicable nullable numeric values; invalid rows are not silently filled or accepted.
- Local Docker and hosted session execution now use the same data parser, so bounded repair receives the same diagnostic details in both environments. Hosted cleanup remains mandatory. Operation failure marks only the active progress entry as failed rather than rewriting previously completed stage history.
- Project `40db293c-3b7e-4661-aeae-55197bec20f2` recovered under its unchanged approval to build `aa80f02a-ac3e-42c6-9fa6-9d973c00a217`, with six passed checks and no Fabric execution. Independent calculations confirmed three Messi speed events, four pass events, two Blue FC shots on target, and a final clock of 110 seconds. Its 29-entry ZIP is 162,703 bytes with SHA-256 `763868e2f348b7da4108e0788ad6df6c4e789ff68822b863464e57b9782f031a`. The signed-in browser confirmed Package ready, successful ZIP download, visible Deploy, no error, and no overflow at 1440px or 390px.
- Repository-wide checks passed: all 255 backend tests in a clean requirements environment with database integration enabled, all 67 frontend tests, all 12 demo notebook gates, all eight tool tests, TypeScript, lint, and the Next.js production build. The clean Python installation passes `pip check`; an older optional Fabric SDK in the original local environment has conflicting pins and was left untouched. The local API now runs from the verified clean environment.
- Next.js and its matching lint configuration were patched to 15.5.27. The runtime dependency audit reports zero vulnerabilities. The explicit development audit still reports five high-severity findings in the `braces` lint-tool dependency chain; npm's proposed forced fix would downgrade the framework configuration and was not applied. This is a remaining build-tool risk, not evidence that all repository risks are resolved. No hosted deployment or GitHub action was performed in this pass.
- Fresh-start reliability checks now exercise the original brief through design, test-only approval, uncached generation, package checks, and ZIP export in temporary state. `tools/authoring_smoke.py journey --project <source-id> --tenant <tenant-id>` does not approve or modify the source project and never deploys to Fabric. Two consecutive final runs of the unchanged football brief passed all six package checks and exported valid ZIPs, using 7 and 12 design calls respectively and 5 generation calls each.
- Coordinator output is constrained to actual component IDs. Initial and internal-repair specialist output is constrained to the assigned components and types, with item changes omitted for field-only work. This prevents the reported out-of-scope patch failures at generation time while retaining the server-side guards. Generic scenario and architect failures remain bounded and logged as constraint metadata, not raw model content.
- Data generation receives its actual output schema, validates KQL-compatible non-null text before building workloads, and stops immediately if data validation fails after repair. It no longer generates notebooks against an empty table list or masks the data error as a notebook-path error. Notebook SQL may select multiple columns; independent verification queries still must return a single scalar.
- Final backend verification passed 252 tests with seven database integration tests skipped. Project `b320039b-5104-4a46-9901-5117da056f43` recovered locally to review/version 1 with no blockers, no approval, no build, and no Fabric execution. The signed-in browser confirmed enabled approval and no error. Earlier failed trials were used to find these defects; two final passes are evidence of improvement, not a guarantee for every prompt or a claim of verified Fabric deployment. These changes remain local.
- After the Windows restart, the local API, frontend, Docker runner, and existing model credential were restored. Typed notebook and RTI output checks passed, including the supported scatter-chart mapping. A fresh run of the approved football architecture used no cached artifacts, completed in five model calls, passed all six package checks, and produced a valid ZIP with the requested scatter chart.
- The saved football package (`3078069b-a7fd-4816-9ba8-efea3bebbe3e`) was regenerated under its unchanged architecture approval. Build `015e04af-be0c-4e3a-a971-60dec2088b8b` preserves the previous build in history and includes the approved scatter visual rather than the old table fallback. Explicit regeneration keeps Deploy unavailable until the new build passes; only generation checkpoints are cleared.
- Frozen-data checks independently confirmed five table counts (22 roster rows, 1 match, 2,700 events, 180 player snapshots, 24 team snapshots), Club Azul's final totals (96 completed passes, 8 shots, 54 sprints), and the fictional Messi snapshot (1,780 metres, 12 completed passes, 3 shots, 9 sprints, 82 percent stamina). The saved ZIP is 236,721 bytes with 30 entries and SHA-256 `9efa524a0e97379617d45246559ec6a09b6a02798f95847552a2b993d931f0b0`.
- Final local verification passed 247 backend tests with seven database integration tests skipped. The signed-in browser returned the ZIP with HTTP 200, displayed Package ready and Deploy, and had no horizontal overflow at 1440px or 390px. This verifies generation, checks, export, and controls, not execution of this generated package in Fabric. No Fabric deployment or hosted release was performed during this recovery.
- Design review now runs a bounded internal repair loop before publishing a proposal. Tests cover specialist routing, no publication during repair, exhausted attempts, unchanged component identities, checkpoint reuse, and genuine business questions. The UI presents goals and outcomes before collapsed technical details and explains disabled approval next to the action.
- The saved football draft reached version 4 with no reviewer blockers, all eight original components retained, Messi restored as a clearly synthetic demo label, no approval, no package, and no Fabric execution. Its distance fixture was independently checked: 30 samples with increments 0, then 28 increments of 338 metres, then 336 metres total 9,800; the maximum increment is below the 400-metre threshold. Earlier model-only reviews missed this arithmetic, so a clean model review is not a guarantee of numerical correctness.
- The latest local business-user changes passed the full backend suite, 38 authoring frontend checks, TypeScript, and a production frontend build. Live browser checks confirmed enabled approval, collapsed and expandable technical design, all eight diagram nodes, and no horizontal overflow at 1440px or 390px. These design-review changes are local; they have not been deployed to the dev or public site.
- Package readiness now requires architecture, structure, syntax, safety, deterministic data, and packaging checks. It requires no Fabric execution record. Agents and hosted readiness no longer acquire a Fabric managed-identity token or inspect a capacity, even if old validation settings remain configured.
- ZIP exports contain the exact approved architecture, artifacts, a package-scoped validation receipt, and the shared deployment launcher. Offline ZIP validation requires no Fabric credentials; the explicit deployment command uses the user's own credentials.
- The updated backend suite ran 224 tests with seven database integration tests skipped in that run. After the final query-repair change, all 136 authoring tests passed. All 36 authoring frontend tests, TypeScript checks, and the Next.js production build pass.
- Real notebook and RTI prompt-to-package runs both reached ready with six passed checks, empty execution histories, and valid ZIP exports. The notebook agent receives exact staged paths; unsupported verification queries now enter bounded reviewer-only repair without weakening the parser.
- The signed-in browser shows Package ready, Download ZIP, and Deploy before any Fabric execution. A ZIP request returned HTTP 200 and a valid 150,340-byte archive. Selecting a target enabled Deploy and opened a separate confirmation; cancelling submitted zero deployment requests. The form has no horizontal overflow at 1440px or 390px. No new Fabric workspace was created, and F32 remained paused throughout these generation checks.
- The original live notebook example verified 12 shipments and 3 late shipments. The original RTI example replayed 20 events and verified 4 high-usage readings. Those runs used the local pilot, not the new hosted service identity.
- PostgreSQL replaces local SQLite on the hosted path. Connections require certificate and hostname verification, use Microsoft Entra tokens as passwords, and enforce owner isolation, row locking, project quotas, durable request limits, and an exclusive authoring-runner lease.
- Seven real TLS PostgreSQL container tests cover concurrency, rollback, quotas, durable limits, lease loss, and restart recovery. The regular backend suite also covers refusal of incomplete production settings.
- Remote data execution uses a fresh Azure Container Apps code-interpreter session for each run. The runner verifies the pool's identity, network, lifetime, and concurrency policy before execution; invalid output or unconfirmed cleanup fails validation. The hosted managed identity has now executed the fixed readiness generator, returned valid typed data, and confirmed session cleanup. Full generated-demo validation remains a separate gate.
- Generated notebooks are restricted to supported public data operations, literal staged paths, and supported read-only SQL. Private Spark/JVM access, internal imports, ambient execution objects, and indirect execution paths are rejected.
- The frontend was upgraded within Next.js 15 and its runtime dependency audit reports zero vulnerabilities. Build-only advisories in the braces dependency chain remain unresolved upstream and must be tracked; no forced downgrade or check bypass was applied.
- The previous full frontend run passed all 64 regression tests. The latest Next.js 15.5.26 production build also passed lint, type checking, and static export after the package-only UI changes. The previous database run passed nine checks, including seven real TLS PostgreSQL integration tests.
- The Azure PostgreSQL schema initialization and table-scoped service-identity grants completed successfully through the approved dev management connection. Subsequent readiness requests verified database access through the running application's managed identity.
- Production requirements explicitly include `aiohttp==3.14.3`, required by the asynchronous Azure identity clients. A clean production-only environment passed identity initialization and dependency checks. The sandbox parser reads the service's flat `properties.stdout` and `properties.stderr` fields and requires explicit successful execution status; seven focused sandbox tests pass.
- The actual signed-in local Create screen loads saved projects. Live verification found and fixed a CSS-module/Fluent class-name collision and nonwrapping long error messages. The updated screen has no horizontal overflow at 1440px or 390px; the final production build, type checking, and focused UI regression checks pass. This local UI evidence does not replace the complete staged workflow.

### Hosted configuration

Use [the staging template](../infra/authoring/main.bicep) and [the database initialization command](../tools/authoring_db.py). The template creates only the database, service identity, session pool, and scoped role assignments in its target resource group. It no longer creates a Fabric validation identity. It does not enable the application or change Fabric tenant settings.

1. Provision PostgreSQL with Entra-only authentication, backups, and explicit network access. The staging SKU is B1ms with 32 GiB storage and no high availability; production availability and sizing must be chosen deliberately.
2. Initialize identity mapping in the server's `postgres` database and the application schema in `authoring`. Azure's principal-list function returns `rolname`. Grant the service identity only CONNECT, schema USAGE, and SELECT/INSERT/UPDATE/DELETE on the authoring tables. Do not give it database-admin or role-creation permissions.
3. Set `AUTHORING_DATABASE_URL` without a password and with `sslmode=verify-full`. Configure its explicit managed identity client ID. Initialize the schema before enabling the application; the web service does not run privileged migrations.
4. Configure the session pool endpoint and exact Azure resource ID. The pool must use PythonLTS, no attached identities or secrets, EgressDisabled, a maximum lifetime policy of 300 idle seconds, and at most five allocated sessions. Azure requires a minimum pool concurrency limit of five; the application still allows only two active authoring operations. The configured session APIs are preview and need lifecycle monitoring.
5. Assign the service identity Session Executor and policy-read access only on that pool. Code inside the pool receives neither the service identity nor tenant credentials.
6. Do not configure Fabric access for the authoring agents. No validation tenant, capacity, or Fabric managed identity is required. Legacy `AUTHORING_VALIDATION_*` values do not enable Fabric execution during preparation. Deployment uses the authenticated user's tokens only after their Deploy action.
7. Preserve Fabby's existing model configuration and identity. For a staged rollout, set `AUTHORING_ALLOWED_OWNERS` to the verified pilot users and use an explicit frontend CORS allowlist.
8. Run one backend worker on one host instance. The PostgreSQL runner lease rejects a second active authoring runner. Scale-out requires a separate coordinated worker design; do not turn on App Service autoscale for this configuration.
9. Call the authenticated, operator-only `POST /api/authoring/readiness` endpoint with an empty JSON body to test database access and a fixed isolated execution with cleanup. It returns `fabric_access: not_required` and never calls Fabric. It requires an explicit operator allowlist, accepts no generated code, and works while authoring is disabled. A passing component check does not replace the full live user workflow.
10. Confirm the readiness checks below before enabling `AUTHORING_ENABLED` and building the frontend with `NEXT_PUBLIC_AUTHORING_ENABLED=1`. Production configuration cannot fall back to local Docker or SQLite.

### Remaining release gates

- Confirm the effective least-privilege grants in the final release environment. Hosted database access is verified; database-role bootstrap explicitly creates a nonadministrator service principal and grants table access only.
- Extend the successful fixed remote-session probe to the generated-demo determinism and failure cases. Confirm isolation and cleanup for those runs, not only the fixed readiness payload.
- Verify hosted prompt-to-package preparation for both representative workflows without Fabric access. Test target deployment separately using a user's explicit Deploy action and credentials, followed by scoped cleanup when authorized.
- Test the complete authenticated browser journey against the staged API. Browser sign-in, existing-project loading, and responsive rendering are verified against the local API; the staged architecture-to-deployment journey is still pending.
- Exercise hosted restart recovery, unavailable storage, expired/revoked access, and missing validation prerequisites. None may expose Deploy for an unverified package.
- Record platform/API coverage and the remaining build-only dependency advisories in the release decision. The supported adapter list is not a claim to support every Fabric workload or arbitrary Python program.
- Review retention, backup restoration, capacity cost controls, health monitoring, and the single-runner availability limit before a public rollout.
- Public-site deployment and any GitHub actions still require separate approval.

### Staging authorization and status

The user approved the dev-backend update and a new `rg-fdg-authoring-staging` resource group, retained after testing. A fresh allowance permits at most four temporary Fabric workspaces, scoped deletion of those workspaces, and resuming then pausing `fabrictest47`. At this checkpoint, none of those four workspaces has been created and the capacity has not been resumed.

The dev-backend release candidate was deployed with authoring disabled. The session pool is provisioned with EgressDisabled and no identity. PostgreSQL is provisioned with password authentication disabled, and the authoring schema and grants were initialized successfully. The repaired infrastructure deployment completed successfully.

The package-only backend is deployed to dev as `4cab5523-1dd9-4486-a426-c46de4ecb349`, confirmed `RuntimeSuccessful` on October 8. Hosted readiness returned database, isolated execution, and session cleanup as passed, with `fabric_access: not_required` and `authoring_enabled: false`. This replaces the rejected capacity-visibility prerequisite. No TLS or network-policy bypass was used. The signed-in browser generation runs used the local backend; hosted prompt-to-package rollout remains a separate release gate.

The previously approved validation managed identity, its `FDG Authoring Validation` security group, and its scoped capacity grant remain provisioned but are not used by the new preparation path. Their deletion or removal requires separate approval. Do not request tenant-administrator access, expand permissions, or provision a temporary Fabric workspace to make authoring ready.

Authoring is confirmed disabled on dev. Its deployment maintenance marker remains set pending verified recovery; existing dev deployment writes are intentionally paused. The staging database and session pool remain provisioned and billable under the user's retention approval. F32 is confirmed Paused, and the fresh four-workspace allowance remains unused. Public production and GitHub were not changed. Do not describe this staging state as a completed production release.