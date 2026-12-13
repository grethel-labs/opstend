// A separate context for a supplied URL. Never run the demo's mutating e2e suite here.
import { readFileSync } from "node:fs";
import tls from "node:tls";
import { chromium } from "@playwright/test";

const ops = process.argv.includes("--opstend");
const { OPSTEND_REVIEW_URL: url, OPSTEND_REVIEW_USER: username,
  OPSTEND_REVIEW_PASSWORD: password, OPSTEND_REVIEW_CA: ca } = process.env;
delete process.env.OPSTEND_REVIEW_PASSWORD;
delete process.env.OPSTEND_REVIEW_USER;
const result = { pages: [], blocked: 0 };
const requestOptions = { maxRedirects: 0, timeout: 15000 };

// Retain the distinct recovery facts without names, keys or free-text errors.
function recovery(status) {
  if (!status) return null;
  const { latest_backup, latest_offsite_copy, latest_offsite_verified, latest_restore_test,
    latest_restore_test_ok, latest_restore_from_offsite } = status;
  return { latest_backup, latest_offsite_copy, latest_offsite_verified, latest_restore_test,
    latest_restore_test_ok, latest_restore_from_offsite };
}

async function inventory(api) {
  const session = await api.get("/api/session", requestOptions);
  const { user, demo, version } = await session.json();
  result.session = { signedIn: Boolean(user), demo, version };
  if (!user) {
    result.gap = "Sign-in required";
    return;
  }
  for (const path of ["system-services", "disaster", "offsite", "disaster/inventory"]) {
    const response = await api.get("/api/" + path, requestOptions);
    const entry = { http: response.status() };
    result[path] = entry;
    if (!response.ok()) { result.gap = "Incomplete inventory"; continue; }
    try {
      const data = await response.json();
      if (path === "system-services") {
        entry.slots = data.map(({ slot, provider, applications }) =>
          ({ slot, provider, inUse: applications.filter(a => a.in_use).length }));
      } else if (path === "disaster") {
        entry.ready = data.ready;
        entry.stale = data.stale;
        entry.latest = data.latest?.created ?? null;
        entry.outsideRecorded = Boolean(data.outside);
        if (typeof data.ready !== "boolean" || typeof data.stale !== "boolean") entry.gap = "Unknown state";
      } else if (path === "offsite") {
        entry.configured = Boolean(data.configured);
        entry.applications = data.applications.length;
        entry.withBackup = data.applications.filter(a => a.backup).length;
        entry.withOutsideTimestamp = data.applications.filter(a => a.at).length;
        entry.withErrors = data.applications.filter(a => a.error).length;
      } else {
        entry.slots = data.map(({ slot, provider, inventory, problems, status, providers }) => ({
          slot, provider, kind: inventory?.kind, problems: problems.length,
          controller: recovery(status), applications: providers.map(p => recovery(p.status)),
        }));
      }
    } catch {
      entry.gap = "Unexpected response";
    }
    if (entry.slots && (!entry.slots.length || entry.slots.some(s => !s.slot || !s.provider))) {
      entry.gap = "Missing slots or providers";
    }
    if (entry.gap) result.gap = "Incomplete inventory";
  }
}

async function probe(page, target, name, selector) {
  const row = { name, width: page.viewportSize().width, errors: 0, httpErrors: 0 };
  result.pages.push(row);
  page.on("pageerror", () => row.errors++);
  page.on("requestfailed", request => {
    if (request.failure()?.errorText !== "net::ERR_ABORTED") row.httpErrors++;
  });
  page.on("response", r => { if (r.status() >= 400) row.httpErrors++; });
  try {
    row.http = (await page.goto(target, { timeout: 20000 }))?.status();
    await page.locator(selector).first().waitFor({ timeout: 12000 });
    if (name === "services") {
      const slots = page.locator("main .slots .slot");
      await slots.first().waitFor({ timeout: 12000 });
      row.visibleSlots = await slots.count();
      if (row.visibleSlots !== result["system-services"]?.slots?.length) result.gap = "Slot count mismatch";
    }
    if (name === "recovery") {
      await page.locator("main .card .banner").first().waitFor({ timeout: 12000 });
    }
    await page.evaluate(() => document.fonts.ready);
    row.overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    row.rendered = await page.locator("body").evaluate(el => Boolean(el.innerText.trim()));
  } catch {
    row.rendered = false;
  } finally {
    await page.close();
  }
}

async function review() {
  const target = new URL(url);
  if (!["http:", "https:"].includes(target.protocol) || target.username || target.password ||
      (ops && (target.pathname !== "/" || target.search || target.hash)) || Boolean(username) !== Boolean(password) ||
      (username && (!ops || target.protocol !== "https:")) || process.env.NODE_TLS_REJECT_UNAUTHORIZED === "0") {
    result.gap = "Check URL, mode and credentials. Login requires an HTTPS OpsTend origin.";
    return;
  }
  if (ca) tls.setDefaultCACertificates([readFileSync(ca, "utf8")]);
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ baseURL: target.origin, serviceWorkers: "block", acceptDownloads: false });
    // Fetch through Node to use the supplied trust anchor. Never follow redirects with credentials.
    await context.route("**/*", async route => {
      const req = route.request();
      if (new URL(req.url()).origin !== target.origin || !["GET", "HEAD"].includes(req.method())) {
        result.blocked++;
        return route.abort();
      }
      try {
        const response = await route.fetch(requestOptions);
        if (response.status() >= 300 && response.status() < 400) {
          result.blocked++;
          return route.abort();
        }
        await route.fulfill({ response });
      } catch {
        await route.abort().catch(() => {});
      }
    });
    await context.routeWebSocket("**/*", socket => socket.close());
    const api = context.request;
    if (username) {
      const login = await api.post("/api/session", { ...requestOptions, data: { username, password } });
      result.login = login.status();
      if (!login.ok()) {
        result.gap = "Sign-in refused";
        return;
      }
    }
    try {
      if (ops) await inventory(api);
      const routes = ops && result.session?.signedIn
        ? [["home", "/"], ["services", "/#/apps?tab=system"], ["recovery", "/#/settings?tab=recovery"]]
        : [["target", target.href]];
      for (const width of [1440, 390]) {
        for (const [name, path] of routes) {
          const page = await context.newPage();
          await page.setViewportSize({ width, height: 900 });
          const landmark = name === "target" ? process.env.OPSTEND_REVIEW_SELECTOR : "main h1, main [role=heading]";
          await probe(page, path, name, landmark || "h1, [role=heading]");
        }
      }
    } finally {
      if (username) {
        const logout = await api.delete("/api/session", requestOptions);
        result.signedOut = logout.ok() && (await logout.json()).ok === true;
      }
    }
  } finally {
    await browser.close();
  }
}

try {
  await review();
} catch {
  result.gap = "Could not finish. Check URL, certificate, connection and Chromium.";
}
if (result.gap || result.blocked || result.signedOut === false || result.pages.some(p =>
  !p.rendered || p.errors || p.httpErrors || p.overflow || p.http !== 200)) process.exitCode = 1;
console.log(JSON.stringify(result, null, 2));
