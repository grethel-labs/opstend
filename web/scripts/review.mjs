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

// Match configured routes only. Runtime GPU use requires independent request telemetry.
function modelService(data, localModel) {
  const { active, connected, gateway, engines } = data;
  if (typeof active !== "boolean" || typeof connected !== "boolean" || gateway === undefined ||
      !Array.isArray(engines) || engines.some(e => typeof e.connected !== "boolean" ||
        typeof e.gpu !== "boolean" || typeof e.model !== "string")) {
    return { gap: "Unknown model service configuration" };
  }
  const summary = {
    active, connected, gatewayPresent: Boolean(gateway), gpuExecution: "unverified",
    engines: engines.map(e => ({
      connected: e.connected, configuredForGpu: e.gpu,
      matchesSelectedLocalModel: active && localModel ? e.model === localModel : null,
    })),
  };
  if (active && localModel && (!connected || !gateway ||
      !summary.engines.some(e => e.connected && e.matchesSelectedLocalModel))) {
    summary.gap = "No connected gateway engine matches the selected local model";
  }
  return summary;
}

async function inventory(api) {
  const session = await api.get("/api/session", requestOptions);
  const { user, demo, version } = await session.json();
  result.session = { signedIn: Boolean(user), demo, version };
  if (!user) {
    result.gap = "Sign-in required";
    return;
  }
  // Match model IDs in memory. Keep host names, model names and settings out of reports.
  let localModel;
  for (const path of ["system-services", "zorec/status", "model-service", "disaster", "offsite", "disaster/inventory"]) {
    const response = await api.get("/api/" + path, requestOptions);
    const entry = { http: response.status() };
    result[path] = entry;
    if (!response.ok()) { result.gap = "Incomplete inventory"; continue; }
    try {
      const data = await response.json();
      if (path === "system-services") {
        entry.slots = data.map(({ slot, provider, applications }) => ({
          slot, provider, inUse: applications.filter(a => a.in_use).length,
          panelPages: applications.every(a => Array.isArray(a.pages))
            ? applications.reduce((sum, a) => sum + a.pages.length, 0) : null,
        }));
      } else if (path === "zorec/status") {
        if (!["model", "rules"].includes(data.mode) || typeof data.enabled !== "boolean") {
          entry.gap = "Unknown Zorec mode";
        } else {
          entry.mode = data.mode;
          entry.enabled = data.enabled;
          if (data.mode === "model" && data.model?.startsWith("local:")) {
            localModel = data.model.slice("local:".length);
          }
        }
      } else if (path === "model-service") {
        Object.assign(entry, modelService(data, localModel));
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

// Only check the supplied page. The reviewer discovers workflows in the current UI.
async function probe(page, target) {
  const row = { width: page.viewportSize().width, errors: 0, httpErrors: 0 };
  result.pages.push(row);
  page.on("pageerror", () => row.errors++);
  page.on("requestfailed", request => {
    if (request.failure()?.errorText !== "net::ERR_ABORTED") row.httpErrors++;
  });
  page.on("response", r => { if (r.status() >= 400) row.httpErrors++; });
  try {
    row.http = (await page.goto(target, { timeout: 20000 }))?.status();
    await page.waitForFunction(() => Boolean(document.body?.innerText.trim()), undefined, { timeout: 12000 });
    await page.evaluate(() => document.fonts.ready);
    row.overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    row.rendered = true;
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
      for (const width of [1440, 390]) {
        const page = await context.newPage();
        await page.setViewportSize({ width, height: 900 });
        await probe(page, target.href);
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
