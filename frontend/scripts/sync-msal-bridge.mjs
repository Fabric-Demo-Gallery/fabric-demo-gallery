import { copyFileSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

export function syncMsalBridge() {
  const require = createRequire(import.meta.url);
  const packageRoot = path.dirname(require.resolve("@azure/msal-browser/package.json"));
  const source = path.join(packageRoot, "lib", "redirect-bridge", "msal-redirect-bridge.min.js");
  const directory = fileURLToPath(new URL("../public/auth-bridge/", import.meta.url));
  mkdirSync(directory, { recursive: true });
  const destination = path.join(directory, "msal-redirect-bridge.min.js");
  copyFileSync(source, destination);
  return { source, destination };
}
