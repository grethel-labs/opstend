// What reaches the language model, read at a stand-in for the model server: for every page no
// value of a secret the demo knows, no text a person typed, and an outline within its limit.
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { PAGES, settled } from "./pages";

const TYPED = "typed-by-a-person-77";
const OUTLINE = 6000;
const BRANCH = 4000;
const MODEL = `http://127.0.0.1:${Number(process.env.E2E_PORT ?? 8091) + 8}`;
type Sent = { messages: { role: string; content: string | null }[] };

test.use({ serviceWorkers: "block" });

let secrets: string[] = [];

test.beforeAll(async ({ playwright, baseURL }) => {
  const api = await playwright.request.newContext({ baseURL });
  const headers = { "x-csrf-token": (await (await api.get("/api/session")).json()).csrf };
  const { settings } = await (await api.get("/api/zorec/settings")).json();
  const provider = { id: "stand-in", label: "Stand-in", kind: "openai", url: `${MODEL}/v1`, model: "stand-in", context_tokens: 64000, local: true };
  const others = settings.providers.filter((p: { id: string }) => p.id !== provider.id);
  const saved = await api.put("/api/zorec/settings", { headers, data: { settings: { ...settings, enabled: true, active: provider.id, providers: [...others, provider] } } });
  expect(saved.ok(), await saved.text()).toBe(true);
  if (saved.status() === 202) { // the change is a job
    const { job } = await saved.json();
    const approved = await api.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } });
    // Every worker sets the same demo up: another's newer job may have replaced this one, and
    // that worker approves it. What counts is that the stand-in is active.
    const why = approved.ok() ? "" : await approved.text();
    await expect.poll(async () => (await (await api.get("/api/zorec/settings")).json()).settings.active, why).toBe(provider.id);
  }
  secrets = await known(api, headers);
  await api.dispose();
});

/** Every value a person can have shown on a page of the demo, and what its fixtures are made of. */
async function known(api: APIRequestContext, headers: Record<string, string>) {
  const out: string[] = [];
  for (const { id } of await (await api.get("/api/workloads")).json()) {
    const res = await api.get(`/api/workloads/${id}/config`);
    if (!res.ok()) continue;
    for (const block of (await res.json()).blocks)
      for (const item of block.items.filter((i: { revealable: boolean }) => i.revealable)) {
        const shown = await api.post(`/api/workloads/${id}/secrets/${item.name}/reveal`, { headers });
        if (shown.ok()) out.push((await shown.json()).value);
      }
  }
  expect(out.length, "values a person can have shown").toBeGreaterThan(1);
  return [...out, "-not-real", "demo-mail", "demo-value"];
}

/** Type into everything that takes text, in every page; what is typed is made up. */
async function typeEverywhere(page: Page) {
  for (const field of await page.locator("#main input:visible:enabled, #main textarea:visible:enabled").all()) {
    const type = await field.getAttribute("type");
    if (/^(checkbox|radio|number|range|date|time|file|color)$/.test(type ?? "") || !(await field.isEditable())) continue;
    await field.fill(TYPED, { timeout: 2000 }).catch(() => undefined); // it went away as another was filled
  }
}

for (const path of PAGES)
  test(`the model learns of ${path} what it may`, async ({ page, request }) => {
    await settled(page, path);
    await typeEverywhere(page);
    // From the last one: a pressed button reads "Hide", and `.all()` counts by position, so from
    // the first one on, the last positions would name buttons that are not there any more.
    const shows = page.locator("#main").getByRole("button", { name: "Show", exact: true });
    for (const show of (await shows.all()).reverse()) await show.click();
    await expect(shows, "every value that can be shown is on the page").toHaveCount(0);
    const question = `Please describe ${path} at ${Date.now()}`;
    await page.keyboard.press("Control+Shift+K");
    await page.locator("#zorec-q").fill(question);
    await page.locator("#zorec-q").press("Enter");
    await expect(page.locator(".zorec .msg:not(.me) .says")).toContainText("Fine.");
    const sent: string[] = await (await request.get(`${MODEL}/sent`, { params: { about: question } })).json();
    expect(sent).toHaveLength(2); // the question, and again with what page_describe said
    for (const secret of secrets) expect(sent.join(), "a secret went to the model").not.toContain(secret);
    expect(sent.join(), "typed text went to the model").not.toContain(TYPED);

    const { messages } = JSON.parse(sent[1]) as Sent;
    const asked = messages.find((m) => m.role === "user")!.content!;
    const outline = asked.split("<page_data>\n")[1].split("\n</page_data>")[0];
    expect(outline.length).toBeLessThanOrEqual(OUTLINE);
    const told = JSON.parse(outline);
    expect(told.route).toBe(`#${path.split("?")[0]}`);
    expect(told.elements.length, "the page is told as elements").toBeGreaterThan(3);
    if (path === "/settings?tab=ai")
      expect(told.elements.find((e: { id: string }) => e.id === "ai/share-typed/switch")?.can, "what widens his own view").toEqual({ switch: "only a person" });
    expect(messages.find((m) => m.role === "tool")!.content!.length).toBeLessThanOrEqual(BRANCH);
    expect(messages[0].content).not.toContain(told.title || "no title");
  });

// From the model's call over the server to the page: the ids the server names are on it.
test("the server's guidance marks and fills the named parts of the pages", async ({ page }) => {
  const ask = async (tool: string, args: object) => {
    if (!(await page.locator("#zorec-q").isVisible())) await page.keyboard.press("Control+Shift+K");
    await page.locator("#zorec-q").fill(`Please call:${tool} ${JSON.stringify(args)}`);
    await page.locator("#zorec-q").press("Enter");
  };
  const element = (id: string) => page.locator(`#main [data-el="${id}"]`);
  await settled(page, "/jobs");
  for (const section of ["settings", "backups", "jobs"]) {
    await ask("guide_manage_application", { id: "mqtt-broker", section });
    const id = section === "settings" ? "app/settings" : `apps/mqtt-broker/${section === "jobs" ? "past" : "backups"}`;
    await expect(element(id)).toHaveAttribute("data-mark", /important/);
  }
  await ask("guide_identity_provider", {});
  await expect(element("users/identity/import")).toHaveAttribute("data-mark", /important/);
  await ask("guide_application_settings", { id: "mqtt-broker", settings: { username: "desk-sensor" } });
  await expect(page.locator('[name="change-username"]')).toHaveValue("desk-sensor");
  await expect(element("app/settings/username")).toHaveAttribute("data-mark", /edited/);
});
