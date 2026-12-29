import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.E2E_PORT ?? 8091);
const managementPort = port + 3;
// The guide check changes the demo (it adds hosts), so it gets its own one.
const guidePort = port + 1;
// A fleet of the size 1.0 is tested at: 200 machines, 800 VMs and containers, 50 applications.
const largePort = port + 2;
// The walk through the README pictures changes its demo (one shot adds a host).
const shotsPort = port + 4;
// The seam between the update band and the API reads a fresh demo that nothing has changed yet.
const freshPort = port + 6;
// Zorec with a language model: only this demo has one switched on, a stand-in that keeps what it is sent.
const zorecPort = port + 7;
const modelServer = { command: `node e2e/model-server.mjs ${port + 8}`, url: `http://127.0.0.1:${port + 8}/v1/models`, reuseExistingServer: !process.env.CI };
const demo = (listen: number, extra = "") => ({
  command: `uv run python tests/demo_for_browser.py --listen 127.0.0.1:${listen} --demo-delay 0.05${extra}`,
  cwd: "..",
  url: `http://127.0.0.1:${listen}/api/session`,
  reuseExistingServer: !process.env.CI,
  timeout: 60_000,
});

// The static online demo, built from this commit and served as plain files.
const onlinePort = port + 5;
const onlineDemo = {
  command: `node scripts/online-demo.mjs ../dist-online-demo && python3 -m http.server ${onlinePort} --bind 127.0.0.1 --directory ../dist-online-demo`,
  url: `http://127.0.0.1:${onlinePort}/demo-data/en.json`,
  reuseExistingServer: false,
  timeout: 180_000,
};

// axe finds the same in every engine; the other engines run the app's own tests.
const app = { testIgnore: /(management|shop-reasons|mobile|long-text|guide|screenshot-shots|online-demo.*|honest-labels|model-outline|accessibility|look-rules|turns|scale|elements\.perf|\.unit)\.spec\.ts/ };
// Every page with its answers held: Chromium, at the width of a PC and of a phone.
const turns = { fullyParallel: true, testMatch: /turns\.spec\.ts/ };
const management = { testMatch: /management\.spec\.ts/ };
const accessibility = { fullyParallel: true, testMatch: /(accessibility|look-rules)\.spec\.ts/ };
const phone = { fullyParallel: true, testMatch: /mobile\.spec\.ts/ };
// Long unbroken text in a plain 375 px window (see long-text.spec.ts).
const narrow = { testMatch: /long-text\.spec\.ts/ };
const small = { width: 375, height: 812 };
const viewport = { width: 1440, height: 900 };

const chromium = [
  { name: "desktop", use: { ...devices["Desktop Chrome"], viewport }, ...app },
  { name: "desktop-management", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${managementPort}` }, ...management },
  { name: "accessibility", use: { ...devices["Desktop Chrome"], viewport }, ...accessibility },
  { name: "turns", use: { ...devices["Desktop Chrome"], viewport }, ...turns },
  { name: "guide", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 860 }, baseURL: `http://127.0.0.1:${guidePort}` }, testMatch: /(guide|screenshot-shots)\.spec\.ts/ },
  { name: "fresh", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${freshPort}` }, testMatch: /shop-reasons\.spec\.ts/ },
  { name: "zorec", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${zorecPort}` }, fullyParallel: true, testMatch: /(honest-labels|model-outline)\.spec\.ts/ },
  { name: "phone", use: { ...devices["Pixel 7"] }, ...phone },
  { name: "narrow", use: { ...devices["Desktop Chrome"], viewport: small }, ...narrow },
  // Only measures times: one file at a time, or the measurements disturb each other.
  { name: "large", workers: 1, use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${largePort}` }, testMatch: /(scale|elements\.perf)\.spec\.ts/ },
  { name: "online-demo", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${onlinePort}/` }, testMatch: /online-demo.*\.spec\.ts/ },
  // Pure functions, run in Node: no browser and no server needed.
  { name: "unit", testMatch: /\.unit\.spec\.ts/ },
];

// The app itself is also tested in Firefox and in WebKit, the engine of Safari, each
// with a demo of its own: E2E_BROWSER=firefox or webkit. The generated guide and online
// demo are built and checked with Chromium only. Firefox cannot emulate a phone.
const others = {
  firefox: [
    { name: "firefox", use: { ...devices["Desktop Firefox"], viewport }, ...app },
    { name: "firefox-management", use: { ...devices["Desktop Firefox"], viewport, baseURL: `http://127.0.0.1:${managementPort}` }, ...management },
    { name: "firefox-narrow", use: { ...devices["Desktop Firefox"], viewport: small }, ...narrow },
  ],
  webkit: [
    { name: "safari", use: { ...devices["Desktop Safari"], viewport }, ...app },
    { name: "safari-management", use: { ...devices["Desktop Safari"], viewport, baseURL: `http://127.0.0.1:${managementPort}` }, ...management },
    { name: "iphone", use: { ...devices["iPhone 15"] }, ...phone },
    { name: "safari-narrow", use: { ...devices["Desktop Safari"], viewport: small }, ...narrow },
  ],
};
const other = others[process.env.E2E_BROWSER as keyof typeof others];

// Repo Guard also passes these names to Playwright as --project arguments.
// The first of the two passes of a whole local run leaves the speed tests to the second.
const projects = (other ?? chromium).filter((p) => p.name !== process.env.E2E_WITHOUT);

// Local runs without a selection keep every server for their browser.
const selected = new Set(process.env.E2E_PROJECTS?.split(/\s+/) ?? projects.map((p) => p.name));
const servers = [];
if (["desktop", "accessibility", "turns", "phone", "narrow", "firefox", "firefox-narrow", "safari", "iphone", "safari-narrow"].some((name) => selected.has(name))) servers.push(demo(port));
if ([...selected].some((name) => name.endsWith("-management"))) servers.push(demo(managementPort));
if (selected.has("guide")) servers.push(demo(guidePort), demo(shotsPort));
if (selected.has("fresh")) servers.push(demo(freshPort));
if (selected.has("zorec")) servers.push(demo(zorecPort), modelServer);
if (selected.has("large")) servers.push(demo(largePort, " --scale 200"));
if (selected.has("online-demo")) servers.push(onlineDemo);

export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  retries: process.env.CI ? 1 : 0,
  // On a runner every core gets a worker (Playwright's own choice is half of them): the
  // tests mostly wait for the page. The projects that measure times stay at one. WebKit
  // stays at Playwright's choice: with every core busy its tests failed more often.
  workers: process.env.CI && process.env.E2E_BROWSER !== "webkit" ? "100%" : undefined,
  // A trace only on the first retry of a failed test (recording every test costs a third of the run), so a failure that shows only in CI can be looked at.
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "en-US", trace: "on-first-retry", screenshot: "only-on-failure" },
  projects,
  webServer: servers,
});
