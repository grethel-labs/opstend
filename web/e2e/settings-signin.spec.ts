import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// Sign-in security, API access and connections: what only a person does, is drawn so that
// Zorec sees it and cannot do it, and nothing typed or handed out reaches the page index.
// Nothing here changes the demo.
declare const page: NonNullable<Window["page"]>; // in the browser

const index = (tab: Page) => tab.evaluate(async () => { await page.ready(); return page.index(); });
const invoke = (tab: Page, id: string, action: string, input?: unknown) =>
  tab.evaluate(async ([i, a, v]) => { await page.ready(); return page.invoke(i as string, a as string, v); }, [id, action, input]);

test("passwords are typed by a person and never stand in the index", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=signin");
  await tab.locator('input[name="current-password"]').fill("not-a-real-password");
  await tab.locator('input[name="new-password"]').fill("another-made-up-password");
  await tab.locator('input[name="account-password"]').fill("third-made-up-password");
  const all = JSON.stringify(await index(tab));
  for (const typed of ["not-a-real-password", "another-made-up-password", "third-made-up-password"]) expect(all).not.toContain(typed);
  const ids = (await index(tab)).map((e) => e.id);
  for (const id of ["account/password/current", "account/password/new", "account/second-factor/password"]) expect(ids).toContain(id);
  for (const id of ["account/password/change", "account/second-factor/set-up"])
    expect(await invoke(tab, id, "press"), id).toMatchObject({ ok: false });
});

test("what tokens may do is read in the index, and only a person changes it", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=api");
  const rights = (await index(tab)).find((e) => e.id === "api/token-rights")!;
  expect(["Allowed", "Not allowed"]).toContain(rights.value);
  const press = (await index(tab)).find((e) => e.id.startsWith("api/token-rights/"))!;
  expect(await invoke(tab, press.id, "press")).toMatchObject({ ok: false });
});

test("a new token is asked for by elements, and only a person makes one", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=api");
  expect(await invoke(tab, "api/new-token/name", "set", "backup-script")).toEqual({ ok: true });
  for (const id of ["api/new-token/create", "api/agents/hermes", "api/agents/paperclip"])
    expect(await invoke(tab, id, "press"), id).toMatchObject({ ok: false });
  await expect(tab.getByTestId("new-token")).toBeHidden();
});

test("what is asked for a new token is no setting; a start page's token is offered where it may only read", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=api");
  const kinds = async () => Object.fromEntries((await index(tab)).filter((e) => /^api\/(new-token|agents)\//.test(e.id)).map((e) => [e.id, e.kind]));
  expect(await kinds()).toMatchObject({ "api/new-token/name": "field", "api/new-token/kind": "choice", "api/new-token/role": "choice", "api/new-token/days": "choice", "api/agents/role": "choice" });
  expect(Object.values(await kinds())).not.toContain("setting");
  const only = async () => (await index(tab)).some((e) => e.id === "api/new-token/only");
  expect(await only()).toBe(false);
  expect(await invoke(tab, "api/new-token/role", "select", "viewer")).toEqual({ ok: true });
  expect(await only()).toBe(true);
  // The explanation is plain text beside the switch: inside it, it would be drawn in handwriting.
  await expect(tab.locator('[data-el="api/new-token/only"]').locator("xpath=ancestor-or-self::label")).toHaveText("Only the list of web applications");
  expect((await index(tab)).find((e) => e.id === "api/new-token/only-what")?.value).toBe("For a start page or bookmarks: the token reads that list and nothing else.");
  expect(await invoke(tab, "api/new-token/kind", "select", "ai")).toEqual({ ok: true });
  expect(await only()).toBe(false);
});

test("each connected system is a row, and only a person removes one", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=connections");
  const all = await index(tab);
  const list = all.find((e) => e.id === "connections/systems")!;
  expect(list.kind).toBe("list");
  for (const remove of all.filter((e) => /^connections\/systems\/.+\/remove$/.test(e.id)))
    expect(await invoke(tab, remove.id, "press"), remove.id).toMatchObject({ ok: false });
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("nothing sticks out", async ({ page: tab }) => {
    for (const where of ["signin", "api", "connections"]) {
      await settled(tab, `/settings?tab=${where}`);
      expect(await sticksOut(tab), where).toEqual({ out: [], overflow: 0 });
    }
  });
});

test.describe("with a late answer", () => {
  test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser

  test("the page is not ready before the block about token rights is drawn", async ({ page: tab }) => {
    await tab.route("**/api/tokens/settings", async (route) => {
      await new Promise((done) => setTimeout(done, 1500));
      await route.continue();
    });
    await settled(tab, "/settings?tab=general");
    await tab.getByRole("tab", { name: "API access" }).click(); // no new page load: nothing to wait for but the page itself
    expect((await index(tab)).map((e) => e.id)).toContain("api/token-rights");
  });

  for (const [what, address] of [["token rights", "**/api/tokens/settings"], ["list of settings", "**/api/settings/index"]] as const)
    test(`the block about token rights says why, when the ${what} could not be loaded`, async ({ page: tab }) => {
      await tab.route(address, (route) => route.fulfill({ status: 500, json: { detail: "It is not there." } }));
      await settled(tab, "/settings?tab=api");
      await expect(tab.locator('[data-el="api/rights/not-loaded"]')).toHaveText("It is not there.");
    });
});
