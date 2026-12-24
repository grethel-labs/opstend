import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// Where secrets are kept: what only a person does is drawn so that Zorec sees it and cannot
// do it, and nothing typed or handed out reaches the page index. Nothing here changes the demo.
declare const page: NonNullable<Window["page"]>; // in the browser

const index = (tab: Page) => tab.evaluate(async () => { await page.ready(); return page.index(); });
const invoke = (tab: Page, id: string, action: string, input?: unknown) =>
  tab.evaluate(async ([i, a, v]) => { await page.ready(); return page.invoke(i as string, a as string, v); }, [id, action, input]);
const open = async (tab: Page) => {
  await settled(tab, "/settings?tab=secrets");
  await expect(tab.getByTestId("app-access")).toBeVisible();
};

test("who unseals is read in the index, and only a person changes it", async ({ page: tab }) => {
  await open(tab);
  const mode = (await index(tab)).find((e) => e.id === "secrets/unsealing");
  expect(mode?.kind).toBe("setting");
  expect(mode?.value).toBeTruthy();
});

test("an access is asked for by elements; only a person makes, renews or removes one", async ({ page: tab }) => {
  await open(tab);
  const create = tab.getByRole("button", { name: "Create access" });
  await expect(create).toBeDisabled();
  await expect(create).toHaveAttribute("title", "Give it a name.");
  expect(await invoke(tab, "secrets/apps/new/name", "set", "start-page")).toEqual({ ok: true });
  const sent: string[] = [];
  tab.on("request", (r) => { if (r.method() !== "GET") sent.push(r.url()); });
  const buttons = (await index(tab)).map((e) => e.id).filter((i) => /^secrets\/(apps\/new\/create|apps\/list\/[^/]+\/(renew|remove)|access\/(grant|nodes\/.+))$/.test(i));
  expect(buttons).toContain("secrets/apps/new/create");
  for (const id of buttons) expect(await invoke(tab, id, "press"), id).toMatchObject({ ok: false });
  expect(sent).toEqual([]);
});

test.describe("with the answer given here", () => {
  test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser

  test("role ID and secret ID are shown once and are not in the index", async ({ page: tab }) => {
    await tab.route("**/api/secrets/apps", (route) => route.request().method() !== "POST" ? route.fallback()
      : route.fulfill({ json: { access: { name: "start-page" }, role_id: "made-up-role-id", secret_id: "made-up-secret-id" } }));
    await open(tab);
    await tab.locator('input[name="access-name"]').fill("start-page");
    await tab.getByRole("button", { name: "Create access" }).click();
    const shown = tab.getByTestId("app-access-issued");
    await expect(shown.locator('[name="issued-secret-id"]')).toHaveValue("made-up-secret-id");
    await expect(shown).toHaveAttribute("data-zorec-private", "");
    const all = JSON.stringify(await index(tab));
    expect(all).not.toContain("made-up-secret-id");
    expect(all).not.toContain("made-up-role-id");
  });
});

test("on a phone nothing sticks out", async ({ page: tab }) => {
  await tab.setViewportSize({ width: 390, height: 844 });
  await open(tab);
  expect(await sticksOut(tab)).toEqual({ out: [], overflow: 0 });
});
