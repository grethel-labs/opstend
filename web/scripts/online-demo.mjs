// Builds the online demo: the web app plus recordings of the demo server in both
// languages, as static files that any web server (GitHub Pages) can serve.
//
//   node web/scripts/online-demo.mjs <output directory>
//
// Everything is recorded from the demo of exactly this commit, so it never drifts.
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const OUT = resolve(process.argv[2] ?? `${ROOT}site/demo`);
const PORT = Number(process.env.DEMO_PORT ?? 8095);
const BASE = `http://127.0.0.1:${PORT}`;

execFileSync("npx", ["vite", "build", "--base=./", `--outDir=${OUT}`, "--emptyOutDir"], {
  cwd: `${ROOT}web`, stdio: "inherit", env: { ...process.env, VITE_ONLINE_DEMO: "1" },
});

// GitHub Pages cannot send headers, so the demo carries its Content-Security-Policy in
// the page. Beyond the app's own policy it allows what the optional model in the browser
// needs: compiling WebAssembly ('wasm-unsafe-eval'), wllama's worker, which it starts
// from a blob: URL, and fetching the pinned model file from Hugging Face, which
// redirects to its CDN under hf.co (us.aws.cdn.hf.co when this was written).
const CSP = [
  "default-src 'self'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "worker-src 'self' blob:",
  "connect-src 'self' https://huggingface.co https://*.hf.co",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "manifest-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");
const page = `${OUT}/index.html`;
writeFileSync(page, readFileSync(page, "utf8").replace(
  '<meta charset="utf-8" />',
  `<meta charset="utf-8" />\n    <meta http-equiv="Content-Security-Policy" content="${CSP}" />`,
));
if (!readFileSync(page, "utf8").includes("Content-Security-Policy")) throw new Error("the policy did not go into index.html");

// Each language is recorded from a fresh demo: recording makes jobs, and the second
// language must not see those of the first.
let server;
function start() {
  server = spawn("uv", ["run", "opstend", "demo", "--listen", `127.0.0.1:${PORT}`, "--demo-delay", "0.01"], {
    cwd: ROOT, stdio: "ignore", detached: true,
  });
}
async function stop() {
  if (!server) return;
  try { process.kill(-server.pid); } catch { /* already gone */ }
  server = undefined;
  for (let i = 0; i < 100; i++) {
    try { await fetch(`${BASE}/api/session`); } catch { return; }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error("the demo did not stop");
}
process.on("exit", () => { if (server) try { process.kill(-server.pid); } catch { /* gone */ } });

// The key functions of the app itself, so that recording and playing back agree.
// They are plain TypeScript without anything to compile away but the types.
function key(path) {
  const [route, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  const layers = params.get("layers");
  if (layers) params.set("layers", layers.split(",").sort().join(","));
  params.sort();
  const rest = params.toString();
  return decodeURIComponent(route) + (rest ? `?${rest}` : "");
}
function writeKey(method, path, body) {
  const b = body ?? {};
  const asks = b.action ?? b.adapter ?? b.steps?.[0]?.action ?? "";
  return `${method} ${key(path)}${asks ? ` ${asks}` : ""}`;
}

async function wait() {
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(`${BASE}/api/session`)).ok) return;
    } catch { /* not up yet */ }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error("the demo did not start");
}

async function record(lang) {
  let cookie = "";
  let csrf = "";
  const headers = () => ({ "accept-language": lang, cookie, "x-csrf-token": csrf });
  async function call(method, path, body) {
    const res = await fetch(BASE + path, {
      method, headers: { ...headers(), ...(body ? { "content-type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const set = res.headers.get("set-cookie");
    if (set) cookie = set.split(";")[0];
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = null; }
    return { status: res.status, body: data };
  }
  const session = await call("GET", "/api/session");
  csrf = session.body.csrf;
  await call("PUT", "/api/session/lang", { lang });

  const get = {};
  const write = {};
  async function read(path) {
    const found = await call("GET", path);
    if (found.status < 500) get[key(path)] = found;
    return found.status === 200 ? found.body : null;
  }

  const lists = {};
  for (const path of [
    "/api/session", "/api/overview", "/api/hosts", "/api/guests", "/api/services", "/api/network",
    "/api/security", "/api/updates", "/api/app-updates", "/api/jobs", "/api/events?limit=200",
    "/api/catalog", "/api/workloads", "/api/adapter-builds", "/api/cluster", "/api/vpn",
    "/api/policy", "/api/integrations", "/api/notifications", "/api/users", "/api/identity/oidc", "/api/tokens", "/api/web-certificate",
    "/api/account/security", "/api/system-services", "/api/disaster", "/api/offsite", "/api/data-key", "/api/onboarding", "/api/onboarding/vpn-plan",
    "/api/proxmox", "/api/zorec/status", "/api/zorec/settings", "/api/zorec/selection",
    "/api/push", "/api/secrets", "/api/secrets/access", "/api/model-service", "/api/vulnerability-data",
    "/api/network/modules", "/api/public-entry", "/api/publications",
  ]) lists[path] = await read(path);
  const translations = lang === "en" ? {} : (await call("GET", `/api/i18n/${lang}`)).body;
  const ids = (value) => (Array.isArray(value) ? value : []).map((x) => x.id).filter(Boolean);
  const enc = encodeURIComponent;

  for (const id of ids(lists["/api/hosts"])) await read(`/api/hosts/${enc(id)}`);
  for (const host of lists["/api/model-service"]?.hosts ?? []) await read(`/api/model-service/choices?host=${enc(host.id)}`);
  for (const id of ids(lists["/api/guests"])) {
    await read(`/api/guests/${enc(id)}`);
    await read(`/api/proxmox/guests/${enc(id)}/ha`);
  }
  for (const id of ids(lists["/api/jobs"])) await read(`/api/jobs/${id}`);
  for (const id of ids(lists["/api/catalog"])) await read(`/api/catalog/${id}`);
  for (const id of ids(lists["/api/adapter-builds"])) await read(`/api/adapter-builds/${id}`);
  for (const node of lists["/api/cluster"]?.nodes ?? []) {
    await read(`/api/cluster/nodes/${enc(node.id)}/removal`);
    for (const may of [true, false]) await read(`/api/cluster/nodes/${enc(node.id)}/controller?may=${may}`);
  }
  for (const id of ids(lists["/api/workloads"])) {
    for (const part of ["", "/backups", "/recovery", "/updates", "/move-targets", "/publications"]) await read(`/api/workloads/${id}${part}`);
  }
  // Every way the network map can be asked for.
  const layers = ["access", "network", "physical"];
  for (let mask = 1; mask < 8; mask++) {
    const chosen = layers.filter((_, i) => mask & (1 << i)).join(",");
    for (const clients of [false, true]) {
      for (const dark of [false, true]) await read(`/api/network/topology?layers=${chosen}&clients=${clients}&dark=${dark}`);
    }
  }

  // Previews of the things people try: each makes a job that can be approved.
  async function preview(path, body, as = path) {
    const found = await call("POST", path, body);
    if (found.status < 400) {
      write[writeKey("POST", as, body)] = found;
      const id = found.body?.id;
      if (id && found.body.fingerprint) await read(`/api/jobs/${id}`);
    }
    return found;
  }
  for (const guest of lists["/api/guests"] ?? []) {
    for (const action of ["snapshot", "start", "stop", "shutdown", "reboot", "backup"]) {
      await preview(`/api/guests/${enc(guest.id)}/jobs`, { action, params: { name: "demo", description: "" } });
    }
  }
  for (const w of lists["/api/workloads"] ?? []) {
    for (const action of ["start", "stop", "restart", "test", "backup", "remove", "promote"]) {
      await preview(`/api/workloads/${w.id}/actions`, { action });
    }
  }
  for (const adapter of lists["/api/catalog"] ?? []) {
    const request = {
      adapter: adapter.id, id: `${adapter.id}-demo`, name: adapter.name, settings: {}, secrets: Object.fromEntries(
        adapter.settings.filter((s) => s.type === "secret" && s.required && !s.generate && !s.template).map((s) => [s.name, "demo-password-123"])),
      environment: "sandbox",
    };
    await preview("/api/workloads/preview", request);
    await preview("/api/workloads", request);
  }
  for (const insight of lists["/api/network"]?.insights ?? []) await preview(`/api/network/insights/${enc(insight.id)}/fix`);
  for (const device of lists["/api/network"]?.devices ?? []) {
    if (device.upgrade_to) {
      await preview("/api/jobs", { title: `Firmware ${device.name}`, target: device.id, steps: [{ action: "unifi.device_upgrade", params: { device: device.id } }] });
    }
  }
  return { catalog: translations, get, write };
}

try {
  mkdirSync(`${OUT}/demo-data`, { recursive: true });
  for (const lang of ["en", "de", "fr", "it", "es"]) {
    start();
    await wait();
    const recording = await record(lang);
    await stop();
    writeFileSync(`${OUT}/demo-data/${lang}.json`, JSON.stringify(recording));
    console.log(`${lang}: ${Object.keys(recording.get).length} answers, ${Object.keys(recording.write).length} previews`);
  }
} finally {
  await stop();
}
