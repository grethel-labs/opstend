import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// Zorec's models and people's API keys: every value is an element, what reaches a server or
// hands out a key is a person's, and a source added here goes to the server as one job.
declare const page: NonNullable<Window["page"]>; // in the browser

const index = (tab: Page) => tab.evaluate(async () => { await page.ready(); return page.index(); });
const invoke = (tab: Page, id: string, action: string, input?: unknown) =>
  tab.evaluate(async ([i, a, v]) => { await page.ready(); return page.invoke(i as string, a as string, v); }, [id, action, input]);

test("a permission that is ticked says what it adds before anything is saved", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=ai");
  const on = (await index(tab)).find((e) => e.id === "ai/permissions/run")!.value === "true";
  expect(await invoke(tab, "ai/permissions/run", "set", !on)).toEqual({ ok: true });
  const diff = (await index(tab)).find((e) => e.id === "ai/permissions/diff")!;
  expect(diff.value).toContain(/* what "Act on its own" adds */ "Fixes problems at night without waiting for you");
  await expect(tab.getByRole("region", { name: "Unsaved changes" })).toContainText("1 change, not saved");
  expect(await invoke(tab, "ai/band/discard", "press")).toEqual({ ok: true });
  expect((await index(tab)).some((e) => e.id === "ai/permissions/diff")).toBe(false);
});

test("an opened source is as wide as the settings under it", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=ai");
  await tab.locator('[data-el$="/edit"][data-el^="ai/providers/"]').first().click();
  const wide = async (selector: string) => (await tab.locator(selector).first().boundingBox())!.width;
  expect(await wide(".settings-source")).toBeGreaterThanOrEqual((await wide('[data-el="ai/models"] select[name="ai-active"] >> xpath=ancestor::div[contains(@class,"setting ") or @class="setting"][1]')) - 1);
});

test("what reaches a model server or hands out a key is a person's", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=ai");
  const sent: string[] = [];
  tab.on("request", (r) => { if (r.method() !== "GET") sent.push(r.url()); });
  const source = (await index(tab)).find((e) => /^ai\/providers\/[^/]+\/edit$/.test(e.id))!.id.replace(/\/edit$/, "");
  expect(await invoke(tab, `${source}/edit`, "press")).toEqual({ ok: true });
  for (const id of [`${source}/test`, `${source}/list`]) {
    expect(await invoke(tab, id, "press"), id).toMatchObject({ ok: true, waits: "confirmation" });
    await tab.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
    await expect(tab.getByRole("dialog")).toHaveCount(0);
  }
  expect(await invoke(tab, "ai/search/now", "press")).toMatchObject({ ok: false });
  // A key somebody just typed goes out by their own press alone.
  await tab.locator('input[type="password"]').first().fill("made-up-key");
  for (const id of [`${source}/test`, `${source}/list`])
    expect(await invoke(tab, id, "press"), id).toMatchObject({ ok: false });
  expect(sent).toEqual([]);
});

test("a new source, its key and its use go to the server as one job; the key is not in the index", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=ai");
  await tab.getByRole("button", { name: "Add", exact: true }).click();
  await tab.locator('[data-el^="ai/providers/preset/"]').first().click();
  const key = tab.locator('input[type="password"]');
  await key.fill("not-a-real-model-key");
  expect(JSON.stringify(await index(tab))).not.toContain("not-a-real-model-key");
  expect(await invoke(tab, "ai/active", "set", await tab.locator('select[name="ai-active"] option').last().getAttribute("value"))).toEqual({ ok: true });
  const answer = tab.waitForResponse("**/api/settings/changes");
  await tab.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  const got = await answer;
  expect(got.ok(), await got.text()).toBe(true);
  expect(Object.keys(got.request().postDataJSON().changes).sort()).toEqual(expect.arrayContaining(["ai/providers"]));
  // Nothing is approved: the demo stays as it is.
  await tab.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(tab.getByText("Not changed yet: the job waits under Jobs.")).toBeVisible();
  const headers = { "x-csrf-token": (await (await tab.request.get("/api/session")).json()).csrf };
  const body = await got.json();
  const job = body.job ?? body;
  expect((await tab.request.post(`/api/jobs/${job.id}/reject`, { headers, data: { reason: "" } })).ok()).toBe(true);
});

test("on the keys page, only a person makes a key", async ({ page: tab }) => {
  await settled(tab, "/keys");
  expect((await index(tab)).map((e) => e.id)).toContain("keys/list");
  if ((await index(tab)).some((e) => e.id === "keys/new/make"))
    expect(await invoke(tab, "keys/new/make", "press")).toMatchObject({ ok: false });
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("nothing sticks out, also with a source opened", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=ai");
    await tab.locator('[data-el$="/edit"][data-el^="ai/providers/"]').first().click();
    expect(await sticksOut(tab)).toEqual({ out: [], overflow: 0 });
    await settled(tab, "/keys");
    expect(await sticksOut(tab)).toEqual({ out: [], overflow: 0 });
  });
});
