const assert = require("node:assert/strict");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { test } = require("node:test");

function checkBuildConfig(statsEnabled, detailSecret) {
  return spawnSync(process.execPath, ["--input-type=module", "-e", "await import('./next.config.mjs')"], {
    cwd: path.resolve(__dirname, ".."),
    encoding: "utf8",
    env: {
      ...process.env,
      NODE_ENV: "production",
      NEXT_PUBLIC_BACKEND_URL: "https://api.example.com",
      NEXT_PUBLIC_STATS_ENABLED: statsEnabled,
      NEXT_PUBLIC_STATS_DETAIL_SECRET: detailSecret,
    },
  });
}

test("Usage builds reject a missing failure-detail key", () => {
  const result = checkBuildConfig("1", "");
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Usage dashboard builds require NEXT_PUBLIC_STATS_DETAIL_SECRET/);
});

test("Usage builds accept a configured failure-detail key", () => {
  const result = checkBuildConfig("1", "stats-test-key");
  assert.equal(result.status, 0, result.stderr);
  assert.doesNotMatch(result.stdout + result.stderr, /stats-test-key/);
});

test("public builds reject the private failure-detail key", () => {
  const result = checkBuildConfig("", "stats-test-key");
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /must not be set for a public build/);
  assert.doesNotMatch(result.stdout + result.stderr, /stats-test-key/);
});

test("public builds remain valid without private details", () => {
  const result = checkBuildConfig("", "");
  assert.equal(result.status, 0, result.stderr);
});