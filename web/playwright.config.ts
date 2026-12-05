import { defineConfig, devices } from "@playwright/test";

const port = 8091;
// The guide check changes the demo (it adds hosts), so it gets its own one.
const guidePort = 8092;
// A fleet of the size 1.0 is tested at: 200 machines, 800 VMs and containers, 50 applications.
const largePort = 8093;
const demo = (listen: number, extra = "") => ({
  command: `uv run opstend demo --listen 127.0.0.1:${listen} --demo-delay 0.05${extra}`,
  cwd: "..",
  url: `http://127.0.0.1:${listen}/api/session`,
  reuseExistingServer: !process.env.CI,
  timeout: 60_000,
});

// The static online demo, built from this commit and served as plain files.
const onlinePort = 8096;
const onlineDemo = {
  command: `node scripts/online-demo.mjs ../dist-online-demo && python3 -m http.server ${onlinePort} --bind 127.0.0.1 --directory ../dist-online-demo`,
  url: `http://127.0.0.1:${onlinePort}/demo-data/en.json`,
  reuseExistingServer: false,
  timeout: 180_000,
};

const app = { testIgnore: /(mobile|long-text|guide|online-demo.*|scale|\.unit)\.spec\.ts/ };
// axe finds the same in every engine; the other engines run the app's own tests.
const engines = { testIgnore: /(mobile|long-text|guide|online-demo.*|accessibility|scale|\.unit)\.spec\.ts/ };
const phone = { testMatch: /mobile\.spec\.ts/ };
// Long unbroken text in a plain 375 px window (see long-text.spec.ts).
const narrow = { testMatch: /long-text\.spec\.ts/ };
const small = { width: 375, height: 812 };
const viewport = { width: 1440, height: 900 };

const chromium = [
  { name: "desktop", use: { ...devices["Desktop Chrome"], viewport }, ...app },
  { name: "guide", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 860 }, baseURL: `http://127.0.0.1:${guidePort}` }, testMatch: /guide\.spec\.ts/ },
  { name: "phone", use: { ...devices["Pixel 7"] }, ...phone },
  { name: "narrow", use: { ...devices["Desktop Chrome"], viewport: small }, ...narrow },
  { name: "large", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${largePort}` }, testMatch: /scale\.spec\.ts/ },
  { name: "online-demo", use: { ...devices["Desktop Chrome"], viewport, baseURL: `http://127.0.0.1:${onlinePort}/` }, testMatch: /online-demo.*\.spec\.ts/ },
  // Pure functions, run in Node: no browser and no server needed.
  { name: "unit", testMatch: /\.unit\.spec\.ts/ },
];

// The app itself is also tested in Firefox and in WebKit, the engine of Safari, each
// with a demo of its own: E2E_BROWSER=firefox or webkit. The generated guide and online
// demo are built and checked with Chromium only. Firefox cannot emulate a phone.
const others = {
  firefox: [
    { name: "firefox", use: { ...devices["Desktop Firefox"], viewport }, ...engines },
    { name: "firefox-narrow", use: { ...devices["Desktop Firefox"], viewport: small }, ...narrow },
  ],
  webkit: [
    { name: "safari", use: { ...devices["Desktop Safari"], viewport }, ...engines },
    { name: "iphone", use: { ...devices["iPhone 15"] }, ...phone },
    { name: "safari-narrow", use: { ...devices["Desktop Safari"], viewport: small }, ...narrow },
  ],
};
const other = others[process.env.E2E_BROWSER as keyof typeof others];

export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "en-US", trace: "off", screenshot: "only-on-failure" },
  projects: other ?? chromium,
  webServer: other ? [demo(port)] : [demo(port), demo(guidePort), demo(largePort, " --scale 200"), onlineDemo],
});
