// Checks whether Bing has cached a real favicon for the site.
//
// Bing serves th/id/ODF.<hash> for site favicons it holds, and the shared
// th/id/ODLS.<guid> globe placeholder when it has none. That distinction only
// exists in the JS-rendered SERP, so this needs a real browser. The static HTML
// shows the placeholder for every site, including ones Bing has icons for.
//
// Run: node scripts/bing-favicon-check.js
// Exit codes: 0 favicon present, 1 placeholder, 2 inconclusive.

const fs = require("fs");
const path = require("path");

// Playwright is not a repo dependency, so fall back to whatever copy npx cached.
function loadChromium() {
  const names = ["playwright", "playwright-core"];
  for (const name of names) {
    try {
      return require(name).chromium;
    } catch {
      /* keep looking */
    }
  }
  const npxCache = path.join(process.env.LOCALAPPDATA || "", "npm-cache", "_npx");
  if (fs.existsSync(npxCache)) {
    for (const dir of fs.readdirSync(npxCache)) {
      for (const name of names) {
        const candidate = path.join(npxCache, dir, "node_modules", name);
        if (fs.existsSync(candidate)) return require(candidate).chromium;
      }
    }
  }
  console.error("Playwright not found. Run once: npx --yes playwright install chromium");
  process.exit(2);
}

const chromium = loadChromium();

const DOMAIN = "fabricdemogallery.com";
const FAVICON_URL = "https://www.fabricdemogallery.com/favicon.ico";
const QUERIES = ["fabric demo gallery", "fabric demo gallery deploy microsoft fabric demos"];
const MAX_ATTEMPTS = 6;

// Default headless Chromium gets a localised SERP with every icon stubbed out,
// which makes the probe useless. A real user agent plus a pinned market fixes it.
const USER_AGENT =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36";

async function checkFaviconFile() {
  const res = await fetch(FAVICON_URL, { redirect: "follow" });
  const buf = Buffer.from(await res.arrayBuffer());
  const isIco = buf.length > 6 && buf[0] === 0 && buf[1] === 0 && buf[2] === 1;
  const sizes = [];
  if (isIco) {
    const count = buf.readUInt16LE(4);
    for (let i = 0; i < count; i++) {
      const o = 6 + i * 16;
      sizes.push(`${buf[o] || 256}x${buf[o + 1] || 256}`);
    }
  }
  return { status: res.status, type: res.headers.get("content-type"), bytes: buf.length, isIco, sizes };
}

async function readSerpIcons(query) {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({
      userAgent: USER_AGENT,
      locale: "en-US",
      viewport: { width: 1400, height: 1000 },
    });
    const page = await context.newPage();
    const url = `https://www.bing.com/search?q=${encodeURIComponent(query)}&mkt=en-US&setlang=en-US&cc=US`;
    await page.goto(url, { waitUntil: "networkidle", timeout: 60000 });

    // Bing swaps icons in after hydration, and some SERP variants never do.
    // Wait for at least one real icon so the control group is meaningful.
    await page
      .waitForFunction(
        () =>
          [...document.querySelectorAll("#b_results li.b_algo img")].some((i) =>
            (i.currentSrc || i.src || "").includes("th/id/ODF.")
          ),
        { timeout: 15000 }
      )
      .catch(() => {});

    return await page.evaluate(() => {
      const rows = [];
      document.querySelectorAll("#b_results li.b_algo").forEach((li) => {
        const img = li.querySelector("img");
        const cite = li.querySelector("cite, .tptt");
        if (!img) return;
        const src = img.currentSrc || img.src || "";
        if (!/th\/id\/(ODF|ODLS)\./.test(src)) return;
        rows.push({
          site: cite ? cite.textContent.trim() : "?",
          href: li.querySelector("h2 a")?.href || "",
          placeholder: src.includes("ODLS."),
        });
      });
      return rows;
    });
  } finally {
    await browser.close();
  }
}

(async () => {
  const file = await checkFaviconFile();
  console.log(`favicon.ico  status=${file.status} type=${file.type} bytes=${file.bytes}`);
  console.log(`             valid ico=${file.isIco} sizes=${file.sizes.join(", ") || "none"}`);
  if (!file.isIco || !file.sizes.includes("32x32")) {
    console.log("WARNING: Bing renders site icons at 32x32 and no 32x32 layer was found.");
  }

  // Bing rotates SERP variants and sometimes serves automation an unrelated
  // result set, so an attempt only counts when our domain ranked AND another
  // result has a real icon, proving icons render at all in this session.
  let usable = null;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS && !usable; attempt++) {
    const query = QUERIES[(attempt - 1) % QUERIES.length];
    const rows = await readSerpIcons(query);
    const ours = rows.filter((r) => (r.href + r.site).includes(DOMAIN));
    const control = rows.filter((r) => !ours.includes(r) && !r.placeholder);
    if (ours.length > 0 && control.length > 0) {
      usable = { rows, ours, control, query };
    } else {
      const why = ours.length === 0 ? "domain did not rank" : "no control icons rendered";
      console.log(`  attempt ${attempt} discarded (${why})`);
    }
  }

  if (!usable) {
    console.log(`\nINCONCLUSIVE after ${MAX_ATTEMPTS} attempts. Re-run, or check the SERP manually.`);
    process.exit(2);
  }

  console.log(`\nquery: "${usable.query}"`);
  for (const r of usable.rows) {
    const mine = usable.ours.includes(r) ? " <-- ours" : "";
    console.log(`  ${r.placeholder ? "placeholder" : "favicon    "}  ${r.site}${mine}`);
  }

  if (usable.ours.every((r) => r.placeholder)) {
    console.log(`\nRESULT: Bing still has NO favicon for ${DOMAIN} (${usable.control.length} other sites do).`);
    process.exit(1);
  }
  console.log(`\nRESULT: Bing is now serving our favicon for ${DOMAIN}.`);
})();
