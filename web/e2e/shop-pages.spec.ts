import { expect, test } from "@playwright/test";
import { overview } from "./shop-fixtures";

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const ai = overview.programs[0];
const detail = {
  ...ai,
  variants: ai.variants.map((v) => ({ ...v, definition: { id: v.adapter, name: "AI gateway", version: v.version, status: "curated",
    network: { egress: v.egress, egress_hosts: [] }, devices: [], services: [{ name: "gateway", ports: [{ container: 8080, protocol: "tcp", exposure: "lan", hostname: null }], volumes: [], image: null, cpus: 1, memory_mb: 512 }],
    resources: v.resources, settings: [], notes: [] } })),
};

test.beforeEach(async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: overview }));
  await page.route("**/api/apps/programs/inference", (route) => route.fulfill({ json: detail }));
  await page.route("**/api/apps/programs/nothing", (route) => route.fulfill({ status: 404, json: { detail: "unknown program" } }));
  await page.route("**/api/workloads/ai/updates", (route) => route.fulfill({ json: { workload: "ai", name: "AI gateway", policy: "autonomous", checked_at: null, error: "", items: [], adapter: null } }));
});

test("the page of a program shows variants, where it runs, its update and what it may reach", async ({ page }) => {
  await page.goto("/#/apps/program/inference");
  await expect(page.getByRole("heading", { name: "AI gateway", level: 1 })).toBeVisible();
  const variants = page.getByTestId("variant-row");
  await expect(variants).toHaveCount(2);
  await expect(variants.filter({ hasText: "GPU (Vulkan)" })).toBeVisible();
  await expect(page.getByTestId("instance-row")).toContainText("cn-0001");
  await expect(page.getByTestId("update-band")).toHaveAttribute("data-state", "scheduled");
  await expect(page.getByTestId("may-reach")).toContainText("8080");
  await variants.filter({ has: page.getByText("CPU", { exact: true }) }).getByRole("link", { name: "Install" }).click();
  await expect(page).toHaveURL(/#\/apps\/install\/inference\?variant=inference-gateway$/);
});

test("an unknown program says so", async ({ page }) => {
  await page.goto("/#/apps/program/nothing");
  await expect(page.getByText("This program does not exist.")).toBeVisible();
});

test("sources, system services and adding software have pages of their own", async ({ page }) => {
  await page.route("**/api/catalog/sources", (route) => route.fulfill({ json: { sources: [{ id: "github-1", kind: "github", enabled: true, owner: "grethel-labs", topic: "opstend", images: [] }], hosts: ["api.github.com"], topic: "opstend", label: "x" } }));
  await page.route("**/api/catalog/published", (route) => route.fulfill({ json: { checked_at: null, found: [], gaps: [{ source: "grethel-labs", subject: "x/y", text: "It has no release yet." }], looking: false, enabled: true } }));
  await page.goto("/#/apps/sources");
  await expect(page.getByRole("heading", { name: "Sources", level: 1 })).toBeVisible();
  await expect(page.getByLabel("Organisation or user")).toHaveValue("grethel-labs");
  await expect(page.getByText(/It has no release yet/)).toBeVisible();
  await page.goto("/#/apps/system");
  await expect(page.getByRole("heading", { name: "System services", level: 1 })).toBeVisible();
  await page.goto("/#/apps/add");
  await expect(page.getByRole("link", { name: "Write the adapter yourself" })).toBeVisible();
  await page.goto("/#/apps/add?tab=compare");
  await expect(page.getByRole("heading", { name: "Compare software", level: 1 })).toBeVisible();
});

test("a waiting version is tried or approved per adapter that has one", async ({ page }) => {
  const asked: string[] = [];
  const waiting = { version: "1.8.0", status: "waits", reasons: [{ text: "It may reach more than the running version." }], items: [
    { adapter: "inference-gateway", version: "1.8.0", status: "waits", key: "grethel-labs/inference@a", reasons: [] },
    { adapter: "inference-gateway-vulkan", version: "1.8.0", status: "tested", key: null, reasons: [] },
  ] };
  await page.route("**/api/apps/programs/inference", (route) => route.fulfill({ json: { ...detail, waiting } }));
  await page.route("**/api/catalog/published/approve", (route) => { asked.push(`approve ${route.request().postDataJSON().key}`); return route.fulfill({ json: { saved: "x" } }); });
  await page.route("**/api/catalog/inference-gateway-vulkan/approve", (route) => { asked.push("approve vulkan"); return route.fulfill({ json: {} }); });
  await page.goto("/#/apps/program/inference");
  const items = page.getByTestId("waiting-item");
  await expect(items).toHaveCount(2);
  await items.nth(0).getByRole("button", { name: "Approve version 1.8.0" }).click();
  await items.nth(1).getByRole("button", { name: "Approve version 1.8.0" }).click();
  await expect.poll(() => asked).toEqual(["approve grethel-labs/inference@a", "approve vulkan"]);
  await expect(items.nth(1).getByRole("link", { name: "Try version 1.8.0 in a sandbox" })).toHaveAttribute("href", /install\/inference-gateway-vulkan\?pending=1$/);
});

test("trying a waiting version opens what the server made of it", async ({ page }) => {
  // A newer release of an approved entry waits beside it; one of a built-in adapter becomes a draft of its own.
  let made: { saved: string; pending: string | null } = { saved: "inference-gateway-1-8-0", pending: null };
  const waiting = { version: "1.8.0", status: "waits", reasons: [], items: [
    { adapter: "inference-gateway", version: "1.8.0", status: "waits", key: "grethel-labs/inference@a", reasons: [] } ] };
  await page.route("**/api/apps/programs/inference", (route) => route.fulfill({ json: { ...detail, waiting } }));
  await page.route("**/api/catalog/published/take", (route) => route.fulfill({ json: made }));
  const press = async () => {
    await page.goto("/#/apps/program/inference");
    await page.getByTestId("waiting-item").getByRole("button", { name: "Try version 1.8.0 in a sandbox" }).click();
  };
  await press();
  await expect(page).toHaveURL(/install\/inference-gateway-1-8-0$/);
  made = { saved: "inference-gateway", pending: "1.8.0" };
  await press();
  await expect(page).toHaveURL(/install\/inference-gateway\?pending=1$/);
});

test("installing a program with several variants starts with the variant, then four steps", async ({ page }) => {
  await page.route("**/api/apps/programs/inference/fit", (route) => route.fulfill({ json: { recommended: "inference-gateway-vulkan", variants: [
    { adapter: "inference-gateway", fits: ["cn-0001"], reasons: [] },
    { adapter: "inference-gateway-vulkan", fits: [], reasons: [{ host: "pve-lab-2", text: "no GPU" }] } ] } }));
  await page.goto("/#/apps/install/inference");
  const choices = page.getByTestId("variant-step").locator("label.choice");
  await expect(choices).toHaveCount(2);
  await expect(choices.filter({ hasText: "GPU (Vulkan)" })).toContainText("Recommended");
  await expect(choices.filter({ hasText: "GPU (Vulkan)" })).toContainText("pve-lab-2: no GPU");
  await choices.filter({ hasText: "Fits: cn-0001" }).locator("input").check();
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('[aria-current="step"]')).toHaveText("Step 2 of 4: Settings");
  await expect(page.getByTestId("advanced")).toBeVisible();
});

test("a program with one variant skips the variant step; an adapter id still installs", async ({ page }) => {
  await page.goto("/#/apps/install/whoami");
  await expect(page.getByRole("heading", { name: /^Install /, level: 1 })).toBeVisible();
  await expect(page.getByTestId("variant-step")).toHaveCount(0);
});

test("every source has its own switch to follow new releases", async ({ page }) => {
  const saved: { sources: { id: string; follow: boolean }[] }[] = [];
  await page.route("**/api/catalog/sources", (route) => {
    if (route.request().method() === "PUT") { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: { sources: [{ id: "github-1", kind: "github", enabled: true, follow: true, owner: "grethel-labs", topic: "opstend", images: [] }], hosts: [], topic: "opstend", label: "x" } });
  });
  await page.route("**/api/catalog/published", (route) => route.fulfill({ json: { checked_at: null, found: [], gaps: [], looking: false, enabled: true } }));
  await page.goto("/#/apps/sources");
  const follow = page.getByTestId("source-follow").getByRole("checkbox");
  await expect(follow).toBeChecked();
  await follow.uncheck();
  await page.getByRole("button", { name: "Save sources" }).click();
  await expect.poll(() => saved[0]?.sources[0].follow).toBe(false);
});

test("the recommended mark is a small pill beside the variant's name", async ({ page }) => {
  await page.route("**/api/apps/programs/inference/fit", (route) => route.fulfill({ json: { recommended: "inference-gateway-vulkan", variants: [] } }));
  await page.goto("/#/apps/install/inference");
  const pill = page.getByTestId("variant-step").locator("label.choice").filter({ hasText: "GPU (Vulkan)" }).locator(".pill");
  await expect(pill).toHaveText("Recommended");
  const box = await pill.boundingBox();
  expect(box!.width).toBeLessThan(150);
});

test("no variant is called recommended when the API found no host that fits", async ({ page }) => {
  await page.route("**/api/apps/programs/inference/fit", (route) => route.fulfill({ json: { recommended: null, variants: [
    { adapter: "inference-gateway-vulkan", fits: [], reasons: [{ host: "vm-1", text: "no GPU" }] } ] } }));
  await page.goto("/#/apps/install/inference");
  await expect(page.getByTestId("variant-step").locator("label.choice").first()).toBeVisible();
  await expect(page.getByTestId("variant-step").locator("label.choice").filter({ hasText: "Recommended" })).toHaveCount(0);
  await expect(page.getByTestId("variant-step").locator("label.choice").filter({ hasText: "vm-1: no GPU" })).toHaveCount(1);
  await expect(page.getByTestId("no-fit")).toContainText("No variant fits a host of this fleet yet");
});

test("the hidden prefix of the building time still leads to the pages", async ({ page }) => {
  await page.goto("/#/apps/shop");
  await expect(page).toHaveURL(/#\/apps$/);
  await expect(page.getByRole("heading", { name: "Applications", level: 1 })).toBeVisible();
  await page.goto("/#/apps/shop/program/whoami");
  await expect(page).toHaveURL(/#\/apps\/program\/whoami$/);
});

test("the install does not go on while a required setting is empty, and says so", async ({ page }) => {
  await page.route("**/api/catalog/whoami", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, settings: [...data.settings, { name: "names", label: "Address or name clients use", type: "string", default: "", required: true, help: "", options: [] }] } });
  });
  await page.goto("/#/apps/install/whoami");
  const next = page.getByRole("button", { name: "Next" });
  await expect(next).toBeDisabled();
  await expect(page.getByTestId("required-hint")).toBeVisible();
  await page.locator('input[name="setting-names"]').fill("10.0.0.1");
  await expect(next).toBeEnabled();
  await expect(page.getByTestId("required-hint")).toHaveCount(0);
});

test("the sources page says when OpsTend looks next, and keeps its parts apart", async ({ page }) => {
  await page.goto("/#/apps/sources");
  await expect(page.getByText(/next look at|looks only when you ask/)).toBeVisible();
  const box = page.getByTestId("look-schedule");
  const sources = page.getByTestId("catalog-sources");
  const a = await box.boundingBox();
  const b = await sources.boundingBox();
  expect(b!.y - (a!.y + a!.height)).toBeGreaterThanOrEqual(12);
});

test("a disconnect that did not happen says why", async ({ page }) => {
  await page.route("**/api/vulnerability-data", async (route) => {
    const state = await (await route.fetch()).json();
    await route.fulfill({ json: { ...state, provider: "external", address: "https://advisories.example.org", pending: null } });
  });
  await page.route("**/api/vulnerability-data/external", (route) => route.fulfill({ status: 409, json: { detail: "Not changed yet: the job waits under Jobs." } }));
  await page.goto("/#/apps/system");
  await page.getByRole("button", { name: "Disconnect" }).click();
  await expect(page.getByTestId("vulnerability-test")).toContainText("the job waits under Jobs");
});

test("a look that could not ask says when the limit ends and how old the list is", async ({ page }) => {
  const gaps = [{ source: "github-1", subject: "", text: "GitHub's limit is used up.", until: "2026-06-01T14:05:00Z", kept_since: "2026-05-30T09:00:00Z" }];
  await page.route("**/api/catalog/published", (route) => route.fulfill({ json: { checked_at: "2026-06-01T13:30:00Z", found: [], gaps, looking: false, enabled: true } }));
  await page.goto("/#/apps/sources");
  const gap = page.getByRole("listitem").filter({ hasText: "GitHub's limit is used up." });
  await expect(gap).toContainText("The limit ends Jun 1");
  await expect(gap).toContainText("What was found May 30");
  await expect(gap).toContainText("is still shown.");
});
