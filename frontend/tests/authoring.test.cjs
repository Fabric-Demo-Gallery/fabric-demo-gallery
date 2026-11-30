const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const ts = require("typescript");

function loadTs(name, globals = {}) {
  const filename = path.resolve(__dirname, "..", "src", "lib", `${name}.ts`);
  const { outputText } = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    fileName: filename,
  });
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    require: specifier => specifier.startsWith("./") ? loadTs(specifier.slice(2), globals) : require(specifier),
    process: { env: { NEXT_PUBLIC_BACKEND_URL: "https://gallery-api.example" } },
    URL, AbortController, setTimeout, clearTimeout, ...globals,
  }, { filename });
  return exports;
}

const authoring = loadTs("authoring");
const presentation = loadTs("authoringPresentation");

test("presentation stops at approval and cannot auto-deploy", () => {
  let state = presentation.presentationReducer(presentation.initialPresentation, { type: "start" });
  for (let count = 0; count < 10; count++) state = presentation.presentationReducer(state, { type: "tick" });
  assert.equal(state.phase, "review");
  assert.equal(state.step, 2);
  assert.equal(presentation.presentationReducer(state, { type: "deploy" }).phase, "review");
  state = presentation.presentationReducer(state, { type: "approve" });
  for (let count = 0; count < 10; count++) state = presentation.presentationReducer(state, { type: "tick" });
  assert.equal(state.phase, "ready");
  assert.equal(state.step, 5);
});

test("presentation pause blocks timers but permits manual stepping", () => {
  let state = presentation.presentationReducer(presentation.initialPresentation, { type: "start" });
  state = presentation.presentationReducer(state, { type: "pause" });
  assert.equal(state.paused, true);
  assert.equal(presentation.presentationReducer(state, { type: "tick" }).step, 0);
  state = presentation.presentationReducer(state, { type: "next" });
  assert.equal(state.step, 1);
  assert.equal(state.paused, true);
  state = presentation.presentationReducer(state, { type: "pause" });
  assert.equal(presentation.presentationReducer(state, { type: "tick" }).step, 2);
});

test("presentation replay clears all readiness and pending deployment state", () => {
  const state = presentation.presentationReducer({ phase: "deploying", step: 5, deploymentStep: 2, paused: true }, { type: "reset" });
  assert.equal(state.phase, "idle");
  assert.equal(state.step, -1);
  assert.equal(state.deploymentStep, 0);
  assert.equal(state.paused, false);
  for (const type of ["tick", "next", "approve", "deploy", "deploymentTick"]) {
    assert.equal(presentation.presentationReducer(state, { type }).phase, "idle");
  }
});

test("deployment preview is bounded and only starts from ready", () => {
  let state = presentation.presentationReducer({ ...presentation.initialPresentation, phase: "ready", step: 5 }, { type: "deploy" });
  assert.equal(state.phase, "deploying");
  for (let count = 0; count < 8; count++) state = presentation.presentationReducer(state, { type: "deploymentTick" });
  assert.equal(state.phase, "complete");
  assert.equal(state.deploymentStep, 4);
  assert.equal(presentation.presentationReducer(state, { type: "deploy" }).phase, "complete");
});

test("agent states distinguish waiting, active and completed work", () => {
  assert.equal(presentation.presentationAgentStatus(presentation.initialPresentation, 0), "waiting");
  const running = { phase: "designing", step: 1, paused: false, deploymentStep: 0 };
  assert.equal(presentation.presentationAgentStatus(running, 0), "done");
  assert.equal(presentation.presentationAgentStatus(running, 1), "active");
  assert.equal(presentation.presentationAgentStatus(running, 2), "waiting");
  assert.equal(presentation.presentationAgentStatus({ ...running, phase: "review", step: 2 }, 2), "done");
});

test("presentation exports label fixtures and never claim deployment readiness", () => {
  for (const scenario of presentation.presentationScenarios) {
    const exported = presentation.presentationExport(scenario, "My custom brief");
    assert.equal(exported.mode, "presentation");
    assert.equal(exported.simulated, true);
    assert.equal(exported.deployable, false);
    assert.equal(exported.brief, "My custom brief");
    assert.equal(exported.tables.length, 5);
    const identifiers = new Set(exported.items.map(item => item.id));
    assert.equal(identifiers.size, exported.items.length);
    for (const item of exported.items) for (const dependency of item.dependsOn) assert.ok(identifiers.has(dependency));
    const dashboard = exported.items.find(item => item.itemType === "KQLDashboard");
    assert.equal(exported.items.find(item => item.id === dashboard.dependsOn[0]).itemType, "KQLDatabase");
  }
});

function projectFixture() {
  const revision = {
    number: 2, fingerprint: "architecture-2", request: "Add a report", change_summary: "Added a report",
    agents: ["architect"], created_at: "2026-10-02T10:00:00Z",
    architecture: {
      title: "Sales", summary: "Sales analytics", requirements: ["Revenue"],
      items: [{ id: "lake", name: "Sales", item_type: "Lakehouse", purpose: "Storage", depends_on: [], agent: "architect" }],
      data_design: "Sales rows", expected_results: ["Revenue totals"], assumptions: [], prerequisites: [], cost_notes: [], blockers: [],
    },
  };
  return {
    id: "project-1", brief: "Sales demo", status: "ready", revisions: [revision], current_revision: revision,
    approval: { revision: 2, fingerprint: "architecture-2", approved_at: "2026-10-02T10:01:00Z" },
    operation_id: null, operation_kind: null, progress: [], error: null, model_calls: 3, model_tokens: 800,
    created_at: "2026-10-02T10:00:00Z", updated_at: "2026-10-02T10:02:00Z", can_deploy: true,
    deployment_job_id: null,
    executions: [{
      id: "validation-2", kind: "validation", revision: 2, architecture: revision.architecture,
      architecture_fingerprint: "architecture-2", package_fingerprint: "package-2", build_id: null,
      operation_id: "prepare-2", workspace_name: "Validation sandbox", workspace_id: "sandbox-2",
      capacity_id: "capacity-1", items: { lake: { id: "lake-2" } }, status: "completed",
      create_attempted: true, workspace_owned: true, cleaned: true, error: null,
      evidence: ["Revenue query returned 250 rows."], job_id: null,
      created_at: "2026-10-02T10:01:00Z", finished_at: "2026-10-02T10:02:00Z",
    }],
    build: {
      id: "build-2", revision: 2, fingerprint: "package-2", created_at: "2026-10-02T10:02:00Z",
      package: { architecture_fingerprint: "architecture-2", artifacts: [], presenter_steps: [] },
      checks: [{ name: "notebook", status: "passed", detail: "Validated" }],
    },
  };
}

test("Deploy requires the server flag even when all local checks pass", () => {
  const project = projectFixture();
  assert.equal(authoring.canDeployProject(project, project.current_revision), true);
  project.can_deploy = false;
  assert.equal(authoring.canDeployProject(project, project.current_revision), false);
});

test("stale approvals and builds cannot expose Deploy", () => {
  for (const mutate of [
    project => { project.approval = null; },
    project => { project.approval.revision = 1; },
    project => { project.approval.fingerprint = "old"; },
    project => { project.build.revision = 1; },
    project => { project.build.package.architecture_fingerprint = "old"; },
    project => { project.build.fingerprint = ""; },
    project => { project.build = null; },
    project => { project.current_revision = null; },
  ]) {
    const project = projectFixture();
    mutate(project);
    assert.equal(authoring.canDeployProject(project, project.current_revision), false);
  }
});

test("failed, unavailable and absent validation checks block Deploy", () => {
  for (const status of ["failed", "unavailable", null]) {
    const project = projectFixture();
    project.build.checks = status ? [{ name: "runtime", status, detail: "Not validated" }] : [];
    assert.equal(authoring.canDeployProject(project, project.current_revision), false);
  }
});

test("only the current review revision without blockers can be approved", () => {
  const project = projectFixture();
  project.status = "review";
  project.approval = null;
  assert.equal(authoring.canApproveArchitecture(project, project.current_revision), true);
  const historical = { ...project.current_revision, number: 1, fingerprint: "old" };
  assert.equal(authoring.canApproveArchitecture(project, historical), false);
  assert.equal(authoring.canReviseArchitecture(project, historical), false);
  project.current_revision.architecture.blockers.push("Unsupported item");
  assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false);
});

test("no historical revision can expose Deploy", () => {
  const project = projectFixture();
  assert.equal(authoring.canDeployProject(project, { ...project.current_revision, number: 1 }), false);
  assert.equal(authoring.canDeployProject(project, { ...project.current_revision, fingerprint: "old" }), false);
});

test("active and stopped states never expose approval or Deploy", () => {
  for (const status of ["designing", "approved", "preparing", "blocked", "deploying", "deployed", "failed", "cancelled", "interrupted"]) {
    const project = { ...projectFixture(), status };
    assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false, status);
    assert.equal(authoring.canDeployProject(project, project.current_revision), false, status);
  }
});

test("in-flight operations lock mutations even when a status snapshot looks ready", () => {
  const project = projectFixture();
  project.operation_id = "operation-1";
  assert.equal(authoring.canDeployProject(project, project.current_revision), false);
  assert.equal(authoring.canReviseArchitecture(project, project.current_revision), false);
  project.status = "review";
  assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false);
});

test("preparation can be revised to revoke approval without waiting for completion", () => {
  for (const status of ["approved", "preparing"]) {
    const project = { ...projectFixture(), status, operation_id: "prepare-2", operation_kind: "prepare" };
    assert.equal(authoring.canReviseArchitecture(project, project.current_revision), true);
    assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false);
    assert.equal(authoring.canReviseArchitecture(project, { ...project.current_revision, number: 1 }), false);
    project.operation_kind = "deploy";
    assert.equal(authoring.canReviseArchitecture(project, project.current_revision), false);
  }
});

test("package readiness enables Deploy without any Fabric execution", () => {
  const project = projectFixture();
  project.executions = [];
  assert.equal(authoring.canDeployProject(project, project.current_revision), true);
  assert.equal(authoring.canDownloadPackage(project), true);
});

test("active runs and unresolved resources still block Deploy", () => {
  for (const mutate of [
    project => { project.executions[0].cleaned = false; },
    project => { project.executions.push({ ...project.executions[0], status: "running" }); },
    project => { project.executions.push({ ...project.executions[0], kind: "deploy", status: "uncertain", cleaned: false }); },
    project => { project.can_deploy = false; },
  ]) {
    const project = projectFixture();
    mutate(project);
    assert.equal(authoring.canDeployProject(project, project.current_revision), false);
    assert.equal(authoring.canDownloadPackage(project), false);
  }
});

test("workspace names match the server target contract", () => {
  for (const name of ["Sales demo", "Demo_01 (test)-2", "  Sales  ", "A".repeat(100)]) {
    assert.equal(authoring.isValidAuthoringWorkspaceName(name), true, name);
  }
  for (const name of ["", "   ", "_Demo", "Sales/demo", "Sales.demo", "<script>", "A".repeat(101)]) {
    assert.equal(authoring.isValidAuthoringWorkspaceName(name), false, name);
  }
});

test("retry is limited to stopped states without an active operation", () => {
  for (const status of ["blocked", "failed", "cancelled", "interrupted"]) {
    const project = { ...projectFixture(), status };
    assert.equal(authoring.canRetryAuthoring(project), true);
    project.operation_id = "operation-1";
    assert.equal(authoring.canRetryAuthoring(project), false);
  }
  assert.equal(authoring.canRetryAuthoring(projectFixture()), false);
});

test("authoring reads use bearer authentication, no cache, and cancellable requests", async () => {
  const requests = [];
  const api = loadTs("authoringApi", {
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return Response.json(projectFixture());
    },
  });
  const controller = new AbortController();
  await api.listAuthoringProjects("test-token", controller.signal);
  await api.getAuthoringProject("test-token", "project /1", controller.signal);
  assert.equal(requests[0].url, "https://gallery-api.example/api/authoring/projects");
  assert.equal(requests[1].url, "https://gallery-api.example/api/authoring/projects/project%20%2F1");
  for (const request of requests) {
    assert.equal(request.method, "GET");
    assert.equal(request.headers.Authorization, "Bearer test-token");
    assert.equal(request.signal, controller.signal);
    assert.equal(request.cache, "no-store");
    assert.equal(request.body, undefined);
  }
});

test("creation, revision and approval send only the exact contract payload", async () => {
  const requests = [];
  const api = loadTs("authoringApi", {
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return Response.json(projectFixture());
    },
  });
  const signal = new AbortController().signal;
  await api.createAuthoringProject("token", "Detailed brief", signal);
  for (const action of [
    { kind: "revise", body: { revision: 2, fingerprint: "architecture-2", request: "Add streaming" } },
    { kind: "approve", body: { revision: 2, fingerprint: "architecture-2" } },
    { kind: "retry", body: {} }, { kind: "cancel", body: {} },
  ]) {
    await api.updateAuthoringProject("token", "project-1", action, signal);
    assert.deepEqual(JSON.parse(requests.at(-1).body), action.body);
    assert.ok(requests.at(-1).url.endsWith(`/${action.kind}`));
  }
  assert.deepEqual(JSON.parse(requests[0].body), { brief: "Detailed brief" });
  assert.ok(requests.every(request => request.method === "POST"));
});

test("deployment pins the package and only accepts a new workspace name", async () => {
  let request;
  const api = loadTs("authoringApi", {
    fetch: async (url, options) => {
      request = { url, ...options };
      return Response.json({ job_id: "job-1" });
    },
  });
  const body = {
    revision: 2, fingerprint: "architecture-2", build_id: "build-2", package_fingerprint: "package-2",
    workspace_name: "New isolated demo", capacity_id: "capacity-1",
  };
  const result = await api.deployAuthoringProject("fabric", "project-1", body,
    { storage: "storage", kusto: "kusto" }, new AbortController().signal);
  assert.equal(result.job_id, "job-1");
  assert.deepEqual(JSON.parse(request.body), body);
  assert.equal(request.headers.Authorization, "Bearer fabric");
  assert.equal(request.headers["X-Storage-Token"], "storage");
  assert.equal(request.headers["X-Kusto-Token"], "kusto");
  assert.equal(JSON.parse(request.body).workspace_id, undefined);
});

test("stale, disabled, stopped and non-JSON failures never become success data", async () => {
  for (const status of [401, 404, 409, 429, 503]) {
    const api = loadTs("authoringApi", {
      fetch: async () => Response.json({ detail: "Service stopped" }, { status }),
    });
    await assert.rejects(api.getAuthoringProject("token", "project-1", new AbortController().signal),
      error => error.status === status && error.message === "Service stopped");
  }
  const api = loadTs("authoringApi", { fetch: async () => new Response("Unavailable", { status: 502 }) });
  await assert.rejects(api.listAuthoringProjects("token", new AbortController().signal), /HTTP 502/);
});

test("package download rejects JSON disguised as a successful ZIP response", async () => {
  const api = loadTs("authoringApi", { fetch: async () => Response.json({ detail: "Not ready" }) });
  await assert.rejects(api.downloadAuthoringPackage("token", "project-1", new AbortController().signal), /validated ZIP/);
});

test("capacity loading follows the existing Fabric endpoint and filters inactive capacity", async () => {
  const api = loadTs("authoringApi", {
    fetch: async (url, options) => {
      assert.equal(url, "https://api.fabric.microsoft.com/v1/capacities");
      assert.equal(options.headers.Authorization, "Bearer fabric");
      return Response.json({ value: [
        { id: "active", state: "Active", displayName: "Demo", sku: "F2" },
        { id: "paused", state: "Suspended", displayName: "Paused", sku: "F2" },
      ] });
    },
  });
  const capacities = await api.listAuthoringCapacities("fabric", new AbortController().signal);
  assert.equal(capacities.length, 1);
  assert.equal(capacities[0].id, "active");
  await assert.rejects(api.listAuthoringCapacities("", new AbortController().signal), /Sign in/);
});

test("invalid architecture dependencies and unsupported types block approval and deployment", () => {
  for (const mutate of [
    items => items.push({ ...items[0] }),
    items => { items[0].depends_on = ["missing"]; },
    items => { items[0].depends_on = [items[0].id]; },
    items => { items[0].item_type = "Unsupported"; },
    items => { items.length = 0; },
  ]) {
    const project = projectFixture();
    mutate(project.current_revision.architecture.items);
    assert.ok(authoring.architectureIssues(project.current_revision.architecture.items).length);
    assert.equal(authoring.canDeployProject(project, project.current_revision), false);
    project.status = "review";
    assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false);
  }
});

test("dependency layout is directed, deterministic and respects measured label heights", () => {
  const { layoutArchitecture } = loadTs("authoringGraph");
  const base = projectFixture().current_revision.architecture.items[0];
  const items = [
    { ...base, id: "report", item_type: "Report", depends_on: ["lake"] },
    { ...base, id: "lake" },
    { ...base, id: "notebook", item_type: "Notebook", depends_on: ["lake"] },
  ];
  const sizes = { lake: { width: 280, height: 320 }, report: { width: 280, height: 160 } };
  const result = layoutArchitecture(items, sizes);
  assert.equal(JSON.stringify(result), JSON.stringify(layoutArchitecture([...items].reverse(), sizes)));
  const lake = result.nodes.find(node => node.id === "lake");
  for (const edge of result.edges) {
    assert.equal(edge.source, "lake");
    assert.ok(edge.points.length >= 2);
    const target = result.nodes.find(node => node.id === edge.target);
    assert.ok(target.position.y >= lake.position.y + 320 + 70);
  }
  const [left, right] = result.nodes.filter(node => node.id !== "lake").sort((first, second) => first.position.x - second.position.x);
  assert.ok(right.position.x - left.position.x >= 280 + 50);
  assert.equal(items[0].id, "report", "layout must not mutate architecture order");
});

test("layout does not fabricate missing dependency nodes or duplicate edges", () => {
  const { layoutArchitecture } = loadTs("authoringGraph");
  const base = projectFixture().current_revision.architecture.items[0];
  const result = layoutArchitecture([
    base, { ...base, id: "report", depends_on: ["lake", "lake", "missing"] },
  ]);
  assert.equal(result.nodes.length, 2);
  assert.equal(result.edges.length, 1);
  assert.equal(result.edges[0].source, "lake");
  assert.equal(result.edges[0].target, "report");
});

test("drafts retain briefs, revision requests, selected project and accepted jobs", () => {
  const draft = { brief: "Detailed brief", requests: { "project-1": "Use a notebook" }, selectedId: "project-1", jobs: { "project-1": "job-1" },
    targets: { "project-1": { workspaceName: "Isolated demo", capacityId: "capacity-1" } } };
  assert.equal(JSON.stringify(authoring.readAuthoringDrafts(JSON.stringify(draft))), JSON.stringify(draft));
  for (const value of [null, "{broken", "null", "17"]) {
    assert.equal(authoring.readAuthoringDrafts(value).brief, "");
  }
  const invalid = authoring.readAuthoringDrafts(JSON.stringify({ brief: {}, requests: { valid: "Keep", bad: 2 }, selectedId: 2, jobs: [] }));
  assert.equal(invalid.requests.valid, "Keep");
  assert.equal(invalid.requests.bad, undefined);
  assert.equal(invalid.selectedId, null);
});

test("package downloads require current approval and completed validation", () => {
  const project = projectFixture();
  assert.equal(authoring.canDownloadPackage(project), true);
  for (const status of ["blocked", "preparing", "deploying", "deployed", "cancelled"]) {
    project.status = status;
    assert.equal(authoring.canDownloadPackage(project), false, status);
  }
  project.status = "ready";
  project.approval.fingerprint = "old";
  assert.equal(authoring.canDownloadPackage(project), false);
});

test("deployment token requirements follow the actual architecture items", () => {
  const base = projectFixture().current_revision.architecture.items[0];
  assert.equal(authoring.deploymentTokenNeeds([base]).storage, true);
  assert.equal(authoring.deploymentTokenNeeds([base]).kusto, false);
  assert.equal(authoring.deploymentTokenNeeds([{ ...base, item_type: "Eventhouse" }]).kusto, true);
  assert.equal(authoring.deploymentTokenNeeds([{ ...base, item_type: "Report" }]).storage, false);
});

test("polling waits for each request and ignores late results after cancellation", async () => {
  const callbacks = new Map();
  const received = [];
  let resolveLoad;
  let loads = 0;
  let signal;
  const api = loadTs("authoringApi", {
    setTimeout: callback => { callbacks.set(1, callback); return 1; },
    clearTimeout: id => callbacks.delete(id),
  });
  const controller = api.pollAuthoringState(currentSignal => {
    signal = currentSignal;
    loads++;
    return new Promise(resolve => { resolveLoad = resolve; });
  }, state => received.push(state), error => { throw error; }, state => state.status === "designing", 2500);
  assert.equal(loads, 1);
  assert.equal(callbacks.size, 0);
  resolveLoad({ status: "designing" });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(callbacks.size, 1);
  const next = callbacks.get(1);
  callbacks.delete(1);
  void next();
  assert.equal(loads, 2);
  assert.equal(callbacks.size, 0);
  controller.abort();
  assert.equal(signal.aborted, true);
  resolveLoad({ status: "ready" });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(received.length, 1);
  assert.equal(callbacks.size, 0);
});

test("polling stops on terminal states and errors without automatic retries", async () => {
  for (const result of ["ready", "failed", "blocked", "cancelled", "interrupted", new Error("Sign-in required")]) {
    let timers = 0;
    const errors = [];
    const received = [];
    const api = loadTs("authoringApi", { setTimeout: () => { timers++; } });
    const controller = api.pollAuthoringState(async () => {
      if (result instanceof Error) throw result;
      return { status: result };
    }, state => received.push(state), error => errors.push(error), authoring.isAuthoringActive, 2500);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(timers, 0);
    assert.equal(errors.length, result instanceof Error ? 1 : 0);
    assert.equal(received.length, result instanceof Error ? 0 : 1);
    controller.abort();
  }
});

test("cancellation clears an already scheduled polling request", async () => {
  const callbacks = new Map();
  const api = loadTs("authoringApi", {
    setTimeout: callback => { callbacks.set(1, callback); return 1; },
    clearTimeout: id => callbacks.delete(id),
  });
  const controller = api.pollAuthoringState(async () => ({ status: "preparing" }), () => {}, () => {}, authoring.isAuthoringActive, 2500);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(callbacks.size, 1);
  controller.abort();
  assert.equal(callbacks.size, 0);
});

function loadTsx(relativePath, imports = {}, environment = {}) {
  const filename = path.resolve(__dirname, "..", relativePath);
  const { outputText } = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
    },
    fileName: filename,
  });
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    process: { env: environment },
    require: specifier => {
      if (Object.hasOwn(imports, specifier)) return imports[specifier];
      if (specifier.endsWith(".css")) return {};
      return require(specifier);
    },
  }, { filename });
  return exports;
}

const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const { SSRProvider, FluentProvider, webDarkTheme } = require("@fluentui/react-components");
const Link = ({ children, href, ...props }) => React.createElement("a", { href, ...props }, children);
const reviewModule = loadTsx("src/app/create/CreateClient.tsx", {
  "next/link": Link,
  "@/lib/AuthProvider": { useAuth: () => ({ getFabricToken: async () => "" }) },
  "@/lib/useAuthoringWorkspace": {},
  "@/lib/authoring": authoring,
  "@/lib/authoringApi": loadTs("authoringApi"),
  "./PresentationStudio": { __esModule: true, default: () => null },
  "./ArchitectureDiagram": {
    __esModule: true,
    default: () => null,
    ArchitectureItemIcon: () => null,
    architectureItemLabel: itemType => itemType,
  },
});

const presentationModule = loadTsx("src/app/create/PresentationStudio.tsx", {
  "@/lib/authoringPresentation": presentation,
  "@xyflow/react": {
    ReactFlow: () => null,
    ReactFlowProvider: ({ children }) => children,
    MarkerType: { ArrowClosed: "arrowclosed" },
  },
  "./ArchitectureDiagram": { ArchitectureItemIcon: () => null, architectureItemLabel: itemType => itemType },
});

function renderPresentation() {
  return renderToStaticMarkup(React.createElement(SSRProvider, null,
    React.createElement(FluentProvider, { theme: webDarkTheme },
      React.createElement(presentationModule.default, { onOpenWorkspace: () => {} }))));
}

test("presentation inherits the gallery theme and leaves focus view optional", () => {
  const source = fs.readFileSync(path.resolve(__dirname, "../src/app/create/PresentationStudio.tsx"), "utf8");
  assert.doesNotMatch(source, /webLightTheme|FluentProvider|createLightTheme/);
  const html = renderPresentation();
  assert.match(html, /data-focused="false"/);
  assert.match(html, /<h1>Create a demo<\/h1>/);
  assert.match(html, /aria-label="Focus view"/);
  assert.match(html, /aria-label="Saved projects"/);
});

test("initial presentation waits for browser readiness and does not offer Deploy", () => {
  const html = renderPresentation();
  assert.match(html, /data-ready="false"/);
  assert.match(html, /data-phase="idle"/);
  assert.match(html, /data-brief-open="true"/);
  assert.match(html, /<button(?=[^>]*type="submit")(?=[^>]*disabled="")[^>]*>[\s\S]*?Create architecture<\/button>/);
  assert.doesNotMatch(html, />Deploy<\/button>/);
});

function renderProject(project, changes = "", jobs = {}, overrides = {}) {
  const workspace = {
    fresh: true, unavailable: false, pending: null, loading: false,
    drafts: { requests: { [project.id]: changes }, jobs, targets: {} },
    refresh: () => {}, stopOrRetry: async () => {}, download: async () => {},
    revise: async () => {}, approve: async () => {}, deploy: async () => {},
    setRequest: () => {}, setTarget: () => {}, setBrief: () => {}, selectProject: () => {}, ...overrides,
  };
  return renderToStaticMarkup(React.createElement(SSRProvider, null,
    React.createElement(FluentProvider, { theme: webDarkTheme },
      React.createElement(reviewModule.ProjectReview, { project, workspace }))));
}

test("rendered Deploy controls appear only for a server-authorized current package", () => {
  const project = projectFixture();
  project.executions = [];
  assert.ok(renderProject(project).includes(">Deploy<"));
  assert.ok(renderProject(project).includes("Not yet run in Fabric."));
  project.can_deploy = false;
  assert.ok(!renderProject(project).includes(">Deploy<"));
  project.can_deploy = true;
  assert.ok(!renderProject(project, "Change the architecture").includes(">Deploy<"));
  project.approval.fingerprint = "old";
  assert.ok(!renderProject(project).includes(">Deploy<"));
  assert.ok(!renderProject(project).includes("Approved revision"));
});

test("rendered stopped and active states never offer Deploy", () => {
  for (const status of ["designing", "review", "preparing", "blocked", "failed", "cancelled", "interrupted", "deploying", "deployed"]) {
    const project = { ...projectFixture(), status };
    const html = renderProject(project);
    assert.ok(!html.includes(">Deploy<"), status);
    assert.ok(html.includes(authoring.authoringStatusLabels[status]), status);
  }
});

test("architecture approval is tenant-free and requires separate deployment", () => {
  const project = { ...projectFixture(), status: "review", approval: null, build: null, can_deploy: false };
  const html = renderProject(project);
  assert.ok(html.includes("Approve proposal"));
  assert.ok(html.includes("Approval starts code generation and package checks."));
  assert.ok(html.includes("No Fabric resources are created until you deploy."));
  assert.ok(!html.includes("An authorized sandbox may run for validation."));
  assert.ok(!html.includes(">Deploy<"));
});

test("business proposal comes before collapsed technical details", () => {
  const project = { ...projectFixture(), status: "review", approval: null, build: null, can_deploy: false };
  const html = renderProject(project);
  assert.ok(html.includes("Your goals"));
  assert.ok(html.includes("What you will see"));
  assert.ok(html.indexOf("What you will see") < html.indexOf("Technical design"));
  assert.match(html, /<details[^>]*><summary>Technical design<\/summary>/);
  assert.doesNotMatch(html, /<details[^>]*\bopen\b[^>]*><summary>Technical design/);
});

test("disabled approval explains why and lets agents repair legacy drafts", () => {
  const project = { ...projectFixture(), status: "review", approval: null, build: null, can_deploy: false };
  project.current_revision.architecture.blockers = ["Conflicting sample counts"];
  const html = renderProject(project);
  assert.ok(html.includes("The agents need to resolve inconsistencies"));
  assert.ok(html.includes("Fix proposal"));
  assert.ok(html.includes('aria-describedby="approval-reason"'));
  assert.equal(authoring.canApproveArchitecture(project, project.current_revision), false);
  project.current_revision.architecture.blockers = [];
  assert.ok(renderProject(project, "Change the outcome").includes("Send or clear your requested changes before approving."));
  assert.ok(renderProject(project, "", {}, { fresh: false }).includes("Refresh the project to reconnect before approving."));
});

test("server deployment jobs survive missing or stale local drafts", () => {
  const project = { ...projectFixture(), status: "deployed", deployment_job_id: "server-job-2", can_deploy: false };
  for (const jobs of [{}, { [project.id]: "outdated-local-job" }]) {
    const html = renderProject(project, "", jobs);
    assert.ok(html.includes("server-job-2"));
    assert.ok(html.includes('href="/monitoring/"'));
    assert.ok(!html.includes("outdated-local-job"));
    assert.ok(!html.includes("Download ZIP"));
  }
  project.deployment_job_id = null;
  assert.ok(!renderProject(project, "", { [project.id]: "outdated-local-job" }).includes("outdated-local-job"));
});

test("preparation keeps the revision editor and measured evidence visible", () => {
  const project = { ...projectFixture(), status: "preparing", operation_kind: "prepare", operation_id: "prepare-2" };
  const html = renderProject(project, "Use a different report");
  assert.ok(html.includes("Requested changes"));
  assert.ok(html.includes("Request revision"));
  assert.ok(html.includes("A revision stops current preparation."));
  assert.ok(html.includes("Sandbox validation"));
  assert.ok(html.includes("Revenue query returned 250 rows."));
  assert.ok(html.includes("Sandbox cleanup confirmed."));
  assert.ok(html.includes("60.0 seconds"));
  assert.ok(!html.includes(">Deploy<"));
  assert.ok(!html.includes("Download ZIP"));
});

test("unsent revisions block export and stale approvals are explained", () => {
  const project = projectFixture();
  assert.ok(!renderProject(project, "Change the architecture").includes("Download ZIP"));
  project.approval.fingerprint = "old";
  assert.ok(renderProject(project).includes("Approval belongs to an earlier architecture."));
});

test("artifact HTML and scripts render as escaped code with validation failures visible", () => {
  const project = projectFixture();
  project.build.checks[0] = { name: "runtime", status: "unavailable", detail: "Model sign-in needs MFA" };
  project.build.package.artifacts = [{
    path: "definition.html", item_id: "lake", kind: "definition",
    content: "<script>globalThis.__authoringPreviewExecuted = true</script><img src=x onerror=alert(1)>",
  }];
  const html = renderProject(project);
  assert.ok(html.includes("&lt;script&gt;"));
  assert.ok(html.includes("&lt;img"));
  assert.ok(html.includes("Model sign-in needs MFA"));
  assert.ok(!html.includes("<script>"));
  assert.ok(!html.includes(">Deploy<"));
  assert.equal(globalThis.__authoringPreviewExecuted, undefined);
});

test("Create page is unavailable unless the exact public feature flag is enabled", () => {
  const CreateClient = () => null;
  for (const flag of [undefined, "", "0", "true", "1"]) {
    const page = loadTsx("src/app/create/page.tsx", {
      "next/navigation": { notFound: () => { throw new Error("NOT_FOUND"); } },
      "./CreateClient": CreateClient,
    }, { NEXT_PUBLIC_AUTHORING_ENABLED: flag });
    if (flag === "1") {
      assert.equal(page.default().type, CreateClient);
      assert.equal(page.metadata.title, "Create a demo");
    } else {
      assert.throws(() => page.default(), /NOT_FOUND/);
      assert.equal(page.metadata.title, "Not found");
    }
    assert.equal(page.metadata.robots.index, false);
  }
});

test("public navigation does not advertise Create when the authoring flag is absent", () => {
  const Passthrough = ({ children }) => children;
  for (const flag of [undefined, "1"]) {
    const shell = loadTsx("src/app/ClientShell.tsx", {
      "next/navigation": { usePathname: () => "/", useServerInsertedHTML: () => {} },
      "next/link": Link,
      "@azure/msal-browser": { BrowserUtils: {} },
      "@/lib/AuthProvider": {
        AuthProvider: Passthrough,
        useAuth: () => ({ account: null, initialized: true, login: async () => {}, logout: () => {} }),
      },
      "@/lib/DeploymentContext": { DeploymentProvider: Passthrough },
      "@/lib/FabbyProvider": { FabbyProvider: Passthrough },
      "@/lib/AdminConsentNote": () => null,
    }, { NEXT_PUBLIC_AUTHORING_ENABLED: flag });
    const html = renderToStaticMarkup(React.createElement(shell.default, null, "Page body"));
    assert.equal(html.includes('href="/create/"'), flag === "1");
    assert.ok(html.includes("Page body"));
  }
});