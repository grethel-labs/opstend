import { defineConfig, devices } from "@playwright/test";

const port = 8091;
// The guide check changes the demo (it adds hosts), so it gets its own one.
const guidePort = 8092;
const demo = (listen: number) => ({
  command: `uv run opstend demo --listen 127.0.0.1:${listen} --demo-delay 0.05`,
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

export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "de-DE", trace: "off" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } }, testIgnore: /(mobile|guide|online-demo)\.spec\.ts/ },
    { name: "guide", use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 860 }, baseURL: `http://127.0.0.1:${guidePort}` }, testMatch: /guide\.spec\.ts/ },
    { name: "phone", use: { ...devices["Pixel 7"] }, testMatch: /mobile\.spec\.ts/ },
    { name: "online-demo", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 }, baseURL: `http://127.0.0.1:${onlinePort}/` }, testMatch: /online-demo\.spec\.ts/ },
  ],
  webServer: [demo(port), demo(guidePort), onlineDemo],
});
