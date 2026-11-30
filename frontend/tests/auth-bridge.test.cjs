const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { test } = require("node:test");
const ts = require("typescript");

const root = path.resolve(__dirname, "..");
const bridgeSetup = import(pathToFileURL(path.join(root, "scripts", "sync-msal-bridge.mjs")));

function loadAuthProvider({ silent, popup, consented = false } = {}) {
  const requests = [];
  const account = { homeAccountId: "test-account", tenantId: "test-tenant" };
  const storage = new Map(consented ? [[`foundry_consent_${account.homeAccountId}`, "1"]] : []);
  const client = {
    async acquireTokenSilent(request) {
      requests.push({ method: "silent", request });
      if (silent) return silent(request);
      throw new Error("interaction_required");
    },
    async acquireTokenPopup(request) {
      requests.push({ method: "popup", request });
      if (popup) return popup(request);
      return { accessToken: "test-only-access-token" };
    },
  };
  function load(name, imports) {
    const module = { exports: {} };
    const source = ts.transpileModule(fs.readFileSync(path.join(root, name), "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    vm.runInNewContext(source, {
      module, exports: module.exports,
      require(name) {
        assert.ok(Object.hasOwn(imports, name), `Unexpected import: ${name}`);
        return imports[name];
      },
      process: { env: { NEXT_PUBLIC_AZURE_CLIENT_ID: "test-client" } },
      localStorage: {
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => storage.set(key, value),
        removeItem: (key) => storage.delete(key),
      },
      console,
    });
    return module.exports;
  }
  const scopes = load("src/lib/msal.ts", {
    "@azure/msal-browser": {
      PublicClientApplication: class { constructor() { return client; } },
      LogLevel: { Warning: 2 },
    },
  });
  let stateIndex = 0;
  const provider = load("src/lib/AuthProvider.tsx", {
    "@/lib/msal": scopes,
    react: {
      ...require("react"),
      useState: (initial) => [stateIndex++ === 1 ? account : initial, () => {}],
      useEffect: () => {},
      useCallback: (callback) => callback,
    },
    "react/jsx-runtime": require("react/jsx-runtime"),
  });
  return { auth: provider.AuthProvider({ children: null }).props.value, requests, storage, scopes, account };
}

test("Foundry consent requests only one resource per popup for a fresh account", async () => {
  const { auth, requests, scopes, account, storage } = loadAuthProvider();
  const prompts = [];
  const result = await auth.ensureFoundryConsent(async (resource, authorize) => {
    assert.equal(requests.filter(({ method }) => method === "popup").length, prompts.length);
    prompts.push(resource);
    await authorize();
    return true;
  });
  assert.equal(result, "ok");
  assert.deepEqual(prompts, ["Azure Storage", "Azure Resource Manager", "Azure AI Search", "Foundry Agent Service"]);
  const popups = requests.filter(({ method }) => method === "popup");
  assert.equal(popups.length, 4);
  for (const { request } of popups) {
    const resources = new Set([...request.scopes, ...(request.extraScopesToConsent ?? [])].map((scope) => new URL(scope).origin));
    assert.equal(resources.size, 1, "A consent popup must not bundle different API resources");
    assert.equal(request.extraScopesToConsent, undefined);
    assert.equal(request.account, account);
    assert.equal(request.redirectUri, scopes.popupRedirectUri);
  }
  assert.equal(storage.get(`foundry_consent_${account.homeAccountId}`), "1");
});

test("Foundry consent stays silent when every service token is available", async () => {
  const { auth, requests } = loadAuthProvider({ silent: async () => ({ accessToken: "test-only-access-token" }) });
  const result = await auth.ensureFoundryConsent(() => assert.fail("No interactive consent expected"));
  assert.equal(result, "ok");
  assert.equal(requests.length, 4);
  assert.ok(requests.every(({ method }) => method === "silent"));
});

test("Foundry consent checks Search even when the Agent token is already available", async () => {
  const { auth, requests } = loadAuthProvider({
    silent: async ({ scopes }) => {
      if (scopes[0].startsWith("https://search.azure.com/")) throw new Error("interaction_required");
      return { accessToken: "test-only-access-token" };
    },
  });
  await auth.ensureFoundryConsent(async (resource, authorize) => {
    assert.equal(resource, "Azure AI Search");
    await authorize();
    return true;
  });
  assert.equal(requests.filter(({ method }) => method === "popup").length, 1);
});

test("Foundry consent cancellation does not open a popup or remember completion", async () => {
  const { auth, requests, storage } = loadAuthProvider();
  assert.equal(await auth.ensureFoundryConsent(async () => false), "cancelled");
  assert.equal(requests.filter(({ method }) => method === "popup").length, 0);
  assert.equal(storage.size, 0);
});

test("Foundry consent retries only missing services after partial cancellation", async () => {
  const granted = new Set();
  const { auth, requests, storage } = loadAuthProvider({
    silent: async ({ scopes }) => {
      if (!granted.has(scopes[0])) throw new Error("interaction_required");
      return { accessToken: "test-only-access-token" };
    },
    popup: async ({ scopes }) => {
      granted.add(scopes[0]);
      return { accessToken: "test-only-access-token" };
    },
  });
  assert.equal(await auth.ensureFoundryConsent(async (resource, authorize) => {
    if (resource !== "Azure Storage") return false;
    await authorize();
    return true;
  }), "cancelled");
  assert.equal(storage.size, 0);
  assert.equal(await auth.ensureFoundryConsent(async (resource, authorize) => {
    assert.notEqual(resource, "Azure Storage");
    await authorize();
    return true;
  }), "ok");
  assert.equal(requests.filter(({ method }) => method === "popup").length, 4);
});

test("Foundry consent propagates popup failure without continuing or remembering consent", async () => {
  const { auth, requests, storage } = loadAuthProvider({ popup: async () => { throw new Error("popup_window_error"); } });
  await assert.rejects(auth.ensureFoundryConsent(async (_resource, authorize) => {
    await authorize();
    return true;
  }), /popup_window_error/);
  assert.equal(requests.filter(({ method }) => method === "popup").length, 1);
  assert.equal(requests.filter(({ method }) => method === "silent").length, 1);
  assert.equal(storage.size, 0);
});

test("Foundry consent preserves remembered optional-service fallback without popup storms", async () => {
  const { auth, requests } = loadAuthProvider({
    consented: true,
    silent: async ({ scopes }) => {
      if (/https:\/\/(search|ai)\.azure\.com\//.test(scopes[0])) throw new Error("interaction_required");
      return { accessToken: "test-only-access-token" };
    },
  });
  assert.equal(await auth.ensureFoundryConsent(() => assert.fail("Remembered Foundry consent should not re-prompt")), "cached-skip");
  assert.equal(requests.length, 4);
});

test("Foundry consent never skips required Azure authorization because optional consent is remembered", async () => {
  const { auth, requests } = loadAuthProvider({ consented: true });
  const prompts = [];
  assert.equal(await auth.ensureFoundryConsent(async (resource, authorize) => {
    prompts.push(resource);
    await authorize();
    return true;
  }), "cached-skip");
  assert.deepEqual(prompts, ["Azure Storage", "Azure Resource Manager"]);
  assert.equal(requests.filter(({ method }) => method === "popup").length, 2);
});

test("Foundry consent reset re-enables authorization for a remembered account", async () => {
  const { auth, requests, storage } = loadAuthProvider({ consented: true });
  auth.resetFoundryConsent();
  assert.equal(storage.size, 0);
  assert.equal(await auth.ensureFoundryConsent(async (_resource, authorize) => { await authorize(); return true; }), "ok");
  assert.equal(requests.filter(({ method }) => method === "popup").length, 4);
});

function loadConsentDialog() {
  const filename = path.join(root, "src/app/demos/[id]/DemoDetailClient.tsx");
  const source = ts.createSourceFile(filename, fs.readFileSync(filename, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const component = source.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "DemoDetailPage");
  const statements = [];
  let capturing = false;
  for (const statement of component.body.statements) {
    if (ts.isVariableStatement(statement)) {
      const name = statement.declarationList.declarations[0].name.getText(source);
      if (name === "[consentResource, setConsentResource]") capturing = true;
      if (name === "handleRetryAuthorization") break;
    }
    if (capturing) statements.push(statement.getText(source));
  }
  assert.ok(statements.length >= 8);
  const compiled = ts.transpileModule(`${statements.join("\n")}\nexports.dialog = {
    request: requestFoundryConsent, continue: handleContinueAuthorization, cancel: cancelFoundryConsent
  };`, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText;
  const exports = {};
  const states = [];
  const updates = [];
  const cleanups = [];
  vm.runInNewContext(compiled, {
    exports,
    useState(initial) {
      const state = { value: initial };
      states.push(state);
      return [initial, (value) => { state.value = value; updates.push(value); }];
    },
    useRef: (current) => ({ current }),
    useEffect: (effect) => cleanups.push(effect()),
  });
  return { ...exports.dialog, states, updates, unmount: () => cleanups.forEach((cleanup) => cleanup()) };
}

test("consent dialog starts authorization synchronously on Continue and prevents duplicate popups", async () => {
  const dialog = loadConsentDialog();
  let opened = 0;
  let complete;
  const authorization = new Promise((resolve) => { complete = resolve; });
  const consent = dialog.request("Azure Storage", () => { opened++; return authorization; });
  assert.equal(opened, 0);
  assert.equal(dialog.states[0].value, "Azure Storage");
  const continuing = dialog.continue();
  assert.equal(opened, 1);
  assert.equal(dialog.states[1].value, true);
  await dialog.continue();
  assert.equal(opened, 1);
  complete();
  await continuing;
  assert.equal(await consent, true);
  assert.equal(dialog.states[0].value, null);
  assert.equal(dialog.states[1].value, false);
});

test("consent dialog cancellation resolves without starting authorization", async () => {
  const dialog = loadConsentDialog();
  const consent = dialog.request("Azure Storage", () => assert.fail("Cancelled consent must not open a popup"));
  dialog.cancel();
  assert.equal(await consent, false);
  await dialog.continue();
  assert.equal(dialog.states[0].value, null);
});

test("consent dialog propagates popup errors and clears its busy state", async () => {
  const dialog = loadConsentDialog();
  const consent = dialog.request("Azure Storage", async () => { throw new Error("popup_window_error"); });
  const rejected = assert.rejects(consent, /popup_window_error/);
  await dialog.continue();
  await rejected;
  assert.equal(dialog.states[0].value, null);
  assert.equal(dialog.states[1].value, false);
});

test("consent dialog unmount cancels pending work and ignores a late popup completion", async () => {
  const dialog = loadConsentDialog();
  let complete;
  const consent = dialog.request("Azure Storage", () => new Promise((resolve) => { complete = resolve; }));
  const continuing = dialog.continue();
  dialog.unmount();
  const previousUpdates = dialog.updates.length;
  assert.equal(await consent, false);
  complete();
  await continuing;
  assert.equal(dialog.updates.length, previousUpdates);
  assert.equal(await dialog.request("Azure AI Search", () => assert.fail("Unmounted consent must not resume")), false);
});

async function callback({ interaction = "popup", query = false, invalid = false, failure = false } = {}) {
  const { syncMsalBridge } = await bridgeSetup;
  const { destination } = syncMsalBridge();
  const state = Buffer.from(JSON.stringify({
    id: "test-correlation-id", meta: { interactionType: interaction },
  })).toString("base64");
  const payload = invalid ? "code=private-test-code" : new URLSearchParams({
    code: "test-only-auth-code", state, ...(failure ? { error: "access_denied" } : {}),
  }).toString();
  const url = new URL(`https://gallery.example/auth.html${query ? "?" : "#"}${payload}`);
  const messages = [];
  const navigation = [];
  const warnings = [];
  const status = { textContent: "", setAttribute(name, value) { this[name] = value; } };
  const storage = new Map([
    ["msal.interaction.status", JSON.stringify({ clientId: "test-client", type: "redirect" })],
    ["msal.test-client.request.origin", "https://gallery.example/monitoring/"],
  ]);
  let closed = false;
  const window = {
    location: url,
    sessionStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
    history: { replaceState: (_state, _title, value) => navigation.push(value) },
    close: () => { closed = true; },
  };
  const context = vm.createContext({
    window, document: { getElementById: () => status },
    URL, URLSearchParams, Uint8Array, TextDecoder, TextEncoder, atob, btoa, setTimeout, clearTimeout,
    BroadcastChannel: class {
      constructor(name) { this.name = name; }
      postMessage(message) { messages.push({ channel: this.name, ...message }); }
      close() {}
    },
    console: { error: (message) => warnings.push(message) },
  });
  vm.runInContext(fs.readFileSync(destination, "utf8"), context);
  await vm.runInContext(fs.readFileSync(path.join(root, "public", "auth-bridge.js"), "utf8"), context);
  return { messages, navigation, warnings, status, payload, closed };
}

test("the exact installed SDK bridge is copied, preserving its distribution/license notices", async () => {
  const { syncMsalBridge } = await bridgeSetup;
  const { source, destination } = syncMsalBridge();
  assert.deepEqual(fs.readFileSync(destination), fs.readFileSync(source));
});

for (const interaction of ["popup", "silent"]) {
  for (const query of [false, true]) {
    test(`${interaction} callback broadcasts ${query ? "query" : "fragment"} response on the correct channel`, async () => {
      const result = await callback({ interaction, query });
      assert.equal(result.messages.length, 1);
      assert.equal(result.messages[0].channel, "test-correlation-id");
      assert.equal(result.messages[0].payload, result.payload);
      assert.equal(result.messages[0].v, 1);
      assert.equal(result.closed, true);
      assert.equal(result.navigation[0], "https://gallery.example/auth.html");
      assert.equal(result.warnings.length, 0);
      assert.match(result.status.textContent, /response delivered/);
    });
  }
}

test("provider errors are returned through the bridge rather than stranded until timeout", async () => {
  const result = await callback({ failure: true });
  assert.equal(result.messages.length, 1);
  assert.ok(result.messages[0].payload.includes("error=access_denied"));
  assert.equal(result.warnings.length, 0);
});

test("invalid callbacks fail visibly without logging authorization data", async () => {
  const result = await callback({ invalid: true });
  assert.equal(result.messages.length, 0);
  assert.equal(result.closed, false);
  assert.equal(result.status.role, "alert");
  assert.match(result.status.textContent, /Sign-in could not finish/);
  assert.ok(result.navigation.every((url) => !url.includes("private-test-code")));
  assert.ok(result.warnings.every((message) => !message.includes("private-test-code")));
});

test("both registered static callbacks load only bridge scripts and support same-origin iframes", () => {
  const config = JSON.parse(fs.readFileSync(path.join(root, "public", "staticwebapp.config.json"), "utf8"));
  for (const name of ["auth.html", "auth-popup.html"]) {
    const html = fs.readFileSync(path.join(root, "public", name), "utf8");
    assert.match(html, /src="\/auth-bridge\/msal-redirect-bridge\.min\.js" defer/);
    assert.match(html, /src="\/auth-bridge\.js" defer/);
    assert.match(html, /id="auth-status"/);
    assert.equal((html.match(/<script\b/g) ?? []).length, 2);
    assert.doesNotMatch(html, /_next\//);
    const headers = config.routes.find((route) => route.route === `/${name}`).headers;
    assert.equal(headers["X-Frame-Options"], "SAMEORIGIN");
    assert.equal(headers["Content-Security-Policy"], "frame-ancestors 'self'");
    assert.equal(headers["Referrer-Policy"], "no-referrer");
    assert.equal(headers["Cache-Control"], "no-store");
    assert.equal(headers["Cross-Origin-Opener-Policy"], undefined);
  }
  assert.equal(config.globalHeaders["X-Frame-Options"], "DENY");
});

test("all silent and popup token requests explicitly use a bridge callback", () => {
  let requests = 0;
  for (const name of ["src/lib/AuthProvider.tsx", "src/app/demos/[id]/DemoDetailClient.tsx"]) {
    const filename = path.join(root, name);
    const source = ts.createSourceFile(filename, fs.readFileSync(filename, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    function inspect(node) {
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) &&
          ["acquireTokenSilent", "acquireTokenPopup", "ssoSilent", "loginPopup"].includes(node.expression.name.text)) {
        requests++;
        const request = node.arguments[0];
        assert.ok(request && ts.isObjectLiteralExpression(request), name);
        assert.ok(request.properties.some((property) =>
          ts.isPropertyAssignment(property) && property.name.getText(source) === "redirectUri" &&
          ["popupRedirectUri", "popupUri"].includes(property.initializer.getText(source))
        ), `Missing bridge redirectUri in ${name}: ${node.getText(source).slice(0, 100)}`);
      }
      ts.forEachChild(node, inspect);
    }
    inspect(source);
  }
  assert.ok(requests >= 7);
});
