const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const ts = require("typescript");

// Use the project's compiler without adding a second test/transpile dependency.
function loadTs(name, globals = {}) {
  const filename = path.resolve(__dirname, "..", "src", "lib", `${name}.ts`);
  const { outputText } = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    fileName: filename,
  });
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    require: (specifier) => loadTs(specifier.replace("./", ""), globals),
    process: { env: { NEXT_PUBLIC_BACKEND_URL: "https://gallery-api.example" } },
    URL, URLSearchParams, AbortController, TextEncoder, ...globals,
  }, { filename });
  return exports;
}

const {
  safeFabbyLink, sanitizeFabbyText, fabbyErrorDraft, buildFabbyHistory,
  fabbyPageLabel, fabbyAnswerBlocks,
  FABBY_ISSUES_URL, FABBY_MESSAGE_LIMIT, FABBY_HISTORY_LIMIT, FABBY_BODY_LIMIT,
} = loadTs("fabby");

test("page context labels use known routes without exposing query details", () => {
  assert.equal(fabbyPageLabel("/monitoring/"), "Deployment Monitoring");
  assert.equal(fabbyPageLabel("/demos/retail-sales/"), "Sales & Inventory Analytics");
  assert.equal(fabbyPageLabel("/industries/retail/"), "Retail");
  assert.equal(fabbyPageLabel("/stats"), "Gallery usage");
  assert.equal(fabbyPageLabel("/unknown"), "Demo Gallery");
  assert.equal(fabbyPageLabel("/demos/not-real"), "Demo details");
});

test("answer layout separates paragraphs, bullets and numbered steps without interpreting HTML", () => {
  const result = fabbyAnswerBlocks(
    "Here's the plan:\r\nMore detail.\r\n\r\n- **Check capacity**\n- Review `permissions`\n\nNext:\n1. Open Monitoring\n2) Select View\n\n<img src=x onerror=alert(1)>"
  );
  assert.deepEqual(JSON.parse(JSON.stringify(result)), [
    { type: "paragraph", lines: ["Here's the plan:", "More detail."] },
    { type: "bullets", lines: ["**Check capacity**", "Review `permissions`"] },
    { type: "paragraph", lines: ["Next:"] },
    { type: "numbered", lines: ["Open Monitoring", "Select View"] },
    { type: "paragraph", lines: ["<img src=x onerror=alert(1)>"] },
  ]);
  assert.equal(fabbyAnswerBlocks(" \n\n").length, 0);
  assert.equal(fabbyAnswerBlocks("A hyphenated-word and 2.5 value.")[0].type, "paragraph");
});

test("history drops only complete oldest exchanges to satisfy exact server limits", () => {
  for (const text of ["x".repeat(4000), "界".repeat(4000), "\u0000".repeat(4000)]) {
    const pairs = Array.from({ length: 5 }, () => [
      { role: "user", content: text }, { role: "assistant", content: text },
    ]).flat();
    const page = "/demos/manufacturing-qc/";
    const history = buildFabbyHistory(pairs, text, page);
    assert.ok(history.length <= 11);
    assert.ok(history.length % 2 === 1);
    history.forEach((message, index) => assert.equal(message.role, index % 2 ? "assistant" : "user"));
    assert.ok(history.reduce((sum, message) => sum + message.content.length, 0) <= FABBY_HISTORY_LIMIT);
    assert.ok(new TextEncoder().encode(JSON.stringify({ messages: history, page })).length <= FABBY_BODY_LIMIT);
    assert.equal(history.at(-1).content, text);
    assert.equal(pairs.length, 10, "must not mutate displayed conversation");
  }
});

test("history retains the five most recent small exchanges and validates message length", () => {
  const history = Array.from({ length: 8 }, (_, index) => [
    { role: "user", content: `Question ${index}` }, { role: "assistant", content: `Answer ${index}` },
  ]).flat();
  const bounded = buildFabbyHistory(history, "Next", "/");
  assert.equal(bounded.length, 11);
  assert.equal(bounded[0].content, "Question 3");
  assert.throws(() => buildFabbyHistory([], "", "/"), /shorten/);
  assert.throws(() => buildFabbyHistory([], "x".repeat(4001), "/"), /shorten/);
});

test("navigation accepts real gallery pages and normalizes trailing slashes", () => {
  for (const url of ["/", "/monitoring", "/demos/manufacturing-qc", "/industries/retail"]) {
    assert.equal(safeFabbyLink(url), url);
  }
  assert.equal(safeFabbyLink("/monitoring/"), "/monitoring");
  assert.equal(safeFabbyLink("/demos/retail-sales/?mode=custom&scenario=ai-ml"),
    "/demos/retail-sales?mode=custom&scenario=ai-ml");
});

test("navigation drops job IDs/secrets and rejects unsafe or nonexistent destinations", () => {
  assert.equal(safeFabbyLink("/monitoring?token=private#secret"), "/monitoring");
  assert.equal(safeFabbyLink("/demos/retail-sales?job_id=private&mode=custom"),
    "/demos/retail-sales?mode=custom");
  for (const url of [
    "javascript:alert(1)", "https://external.example", "//external.example",
    "/\\external.example", "/demos/not-a-demo", "/api/jobs/delete", "/unknown", "/ monitor",
  ]) assert.equal(safeFabbyLink(url), null, url);
});

test("support allows only the exact public gallery Issues page, never query data or lookalikes", () => {
  assert.equal(safeFabbyLink(FABBY_ISSUES_URL), FABBY_ISSUES_URL);
  for (const url of [
    `${FABBY_ISSUES_URL}?body=private-error`,
    `${FABBY_ISSUES_URL}#private-error`,
    `${FABBY_ISSUES_URL}/new`,
    FABBY_ISSUES_URL.replace("github.com", "github.com.evil.example"),
    FABBY_ISSUES_URL.replace("github.com", "github.com@evil.example"),
    "https://github.com/unrelated/repo/issues",
    FABBY_ISSUES_URL.replace("https:", "http:"),
  ]) assert.equal(safeFabbyLink(url), null, url);
});

test("redaction removes common credentials and personal identifiers", () => {
  const input = [
    "Authorization: Bearer fake-token",
    '{"api_key":"test-only-key","client_secret":"test-only-secret"}',
    "AccountKey=test-only-account-key;Password=test-only-password;",
    "eyJfake.eyJclaims.fake_signature",
    "person@example.com 11111111-2222-3333-4444-555555555555",
    "https://example.com/path?sig=test-only-query#test-only-fragment",
  ].join("\n");
  const output = sanitizeFabbyText(input);
  for (const sensitive of [
    "fake-token", "test-only-key", "test-only-secret", "test-only-account-key",
    "test-only-password", "eyJclaims", "person@example.com", "11111111",
    "test-only-query", "test-only-fragment",
  ]) assert.ok(!output.includes(sensitive), sensitive);
  assert.ok(output.includes("https://example.com/path"));
});

test("error drafts preserve helpful error codes and stay within the API message limit", () => {
  const output = fabbyErrorDraft("AADSTS65001 " + "x".repeat(5000), "Ask your admin. ".repeat(500));
  assert.ok(output.includes("AADSTS65001"));
  assert.ok(output.includes("Gallery guidance:"));
  assert.ok(output.length <= FABBY_MESSAGE_LIMIT);
});

test("chat sends only bounded history and page data, with authentication outside the body", async () => {
  const controller = new AbortController();
  let request;
  const api = loadTs("api", {
    fetch: async (url, options) => {
      request = { url, ...options };
      return Response.json({ reply: "Choose a demo.", sources: [{ title: "Gallery", url: "/" }] });
    },
  });
  const messages = [{ role: "user", content: "Guide me" }];
  const reply = await api.chatWithFabby("test-only-fabric-token", messages, "/", controller.signal);
  assert.equal(reply.reply, "Choose a demo.");
  assert.equal(request.url, "https://gallery-api.example/api/fabby/chat");
  assert.equal(request.headers.Authorization, "Bearer test-only-fabric-token");
  assert.deepEqual(JSON.parse(request.body), { messages, page: "/" });
  assert.equal(request.signal, controller.signal);
  assert.equal(request.cache, "no-store");
});

test("chat surfaces auth, rate-limit, service and malformed-response failures", async () => {
  for (const [status, body, expected] of [
    [401, {}, /session needs attention/],
    [429, {}, /too many requests/],
    [503, { detail: "Fabby is not configured." }, /not configured/],
    [422, { detail: [{ msg: "invalid" }] }, /couldn't answer/],
    [200, { reply: "", sources: [] }, /unreadable answer/],
    [200, { reply: "x".repeat(4001), sources: [] }, /unreadable answer/],
    [200, { reply: "Hello", sources: [{ url: "/" }] }, /unreadable answer/],
  ]) {
    const api = loadTs("api", { fetch: async () => Response.json(body, { status }) });
    await assert.rejects(api.chatWithFabby("", [{ role: "user", content: "Hi" }], "/",
      new AbortController().signal), expected);
  }
});
