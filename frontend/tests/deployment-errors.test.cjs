const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const ts = require("typescript");

function load(name) {
  const fileName = path.join(__dirname, "..", "src", "lib", `${name}.ts`);
  const exports = {};
  const { outputText } = ts.transpileModule(fs.readFileSync(fileName, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS }, fileName,
  });
  vm.runInNewContext(outputText, { exports, Response, console }, { filename: fileName });
  return exports;
}

const { readDeploymentError } = load("deploymentErrors");
const { explainError, classifyAuthError } = load("errorHelp");

test("gateway HTML errors do not consume the body twice or blame Fabric", async () => {
  const response = new Response("<html><h1>503 Service Unavailable</h1></html>", { status: 503 });
  const message = await readDeploymentError(response);
  assert.equal(response.bodyUsed, true);
  assert.match(message, /Gallery backend request failed \(HTTP 503\)/);
  assert.doesNotMatch(message, /<html>/);
  const friendly = explainError(message);
  assert.equal(friendly.title, "Gallery service interrupted");
  assert.equal(friendly.retryable, false);
});

test("JSON validation and plain errors retain useful information without echoing arbitrary inputs", async () => {
  assert.equal(await readDeploymentError(Response.json({ detail: "New deployments are temporarily paused for maintenance." }, { status: 503 })),
    "New deployments are temporarily paused for maintenance.");
  assert.equal(await readDeploymentError(Response.json({ detail: [{ msg: "Capacity is required", input: "must-not-echo" }] }, { status: 422 })),
    "Invalid deployment request: Capacity is required");
  assert.equal(await readDeploymentError(new Response("Upstream unavailable", { status: 502 })), "Upstream unavailable");
  assert.match(await readDeploymentError(new Response("", { status: 502 })), /HTTP 502/);
});

test("ambiguous network failures require checking Monitoring before retrying a resource-creating request", () => {
  for (const message of ["Failed to fetch", "fetch failed", "NetworkError when attempting to fetch resource", "Load failed"]) {
    const friendly = explainError(message);
    assert.equal(friendly.retryable, false);
    assert.match(friendly.guidance, /Monitoring/);
    assert.match(friendly.guidance, /duplicate/);
    assert.doesNotMatch(friendly.guidance, /Check your connection and retry/);
  }
});

test("statement-cancelled codes and sign-in timeouts do not overclaim root cause", () => {
  const statement = explainError("System_Cancelled_Session_Statements_Failed");
  assert.match(statement.guidance, /alone does not identify/);
  assert.equal(statement.retryable, false);
  const auth = classifyAuthError("timed_out: See https://aka.ms/msal.js.errors#timed_out for details");
  assert.equal(auth.code, "timed_out");
  assert.match(auth.guidance, /app issue/);
});

test("unavailable Fabric features recommend paid F2+ and distinguish trial limitations", () => {
  for (const message of ["Fabric API 403: The feature is not available", "FeatureNotAvailable"]) {
    const friendly = explainError(message);
    assert.equal(friendly.retryable, false);
    assert.match(friendly.guidance, /paid Fabric F2 or higher \(F2\+\)/);
    assert.match(friendly.guidance, /Premium Per User \(PPU\) does not support non-Power BI Fabric items/);
    assert.match(friendly.guidance, /Trial capacities do not support data agents and some AI features/);
    assert.doesNotMatch(friendly.guidance, /start a free Fabric trial/);
  }
});
