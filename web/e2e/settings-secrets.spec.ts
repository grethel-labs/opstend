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
    // On a phone the two IDs stand below each other and are wide enough to be copied.
    await tab.setViewportSize({ width: 390, height: 844 });
    for (const name of ["issued-role-id", "issued-secret-id"])
      expect((await shown.locator(`[name="${name}"]`).boundingBox())!.width, name).toBeGreaterThan(200);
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

test.describe("in states the demo is not in", () => {
  test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser

  const builtin = { provider: "builtin", address: "", host: "", unseal: "auto", shares: 1, threshold: 1, has_credentials: false, active: false, setting_up: false,
    not_ready: "", problem: "", status: null, shares_to_show: false, waiting: [], secrets: { total: 2, built_in: 2, in_openbao: 0 }, access_data: [] };

  test("without OpenBao, one is run or your own is named; only a person saves an outside one", async ({ page: tab }) => {
    await tab.route("**/api/secrets", (route) => route.fulfill({ json: builtin }));
    await tab.setViewportSize({ width: 390, height: 844 });
    await settled(tab, "/settings?tab=secrets");
    await expect(tab.locator('[name="openbao-host"]')).toBeVisible();
    expect((await index(tab)).find((e) => e.id === "secrets/unsealing")?.value).toBe("Not run by OpsTend");
    // Who unseals is asked before the shares are.
    await expect(tab.locator('[name="openbao-shares"]')).toBeHidden();
    await tab.getByRole("radio", { name: /A person/ }).check();
    await expect(tab.locator('[name="openbao-shares"]')).toHaveValue("3");
    await tab.locator('[name="external-secret"]').fill("made-up-outside-secret");
    expect(JSON.stringify(await index(tab))).not.toContain("made-up-outside-secret");
    expect(await invoke(tab, "secrets/external/save", "press")).toMatchObject({ ok: false });
    expect(await sticksOut(tab)).toEqual({ out: [], overflow: 0 });
  });

  for (const [state, says] of [["missing", "OpsTend needs more rights in OpenBao once"], ["update", "update OpenBao first"]] as const)
    test(`rights that are ${state} are said, and only a person gives them`, async ({ page: tab }) => {
      const rights = { state, provider: "managed", unseal: "manual", threshold: 2, lines: "", problem: "", workload: "openbao" };
      await tab.route("**/api/secrets/apps", (route) => route.fulfill({ json: { rights, accesses: [] } }));
      await open(tab);
      await expect(tab.getByTestId("more-rights")).toContainText(says);
      await expect(tab.locator('input[name="access-name"]')).toBeHidden();
      if (state === "update") return;
      await tab.locator('[name="rights-shares"]').fill("made-up-first-key made-up-second-key");
      expect(JSON.stringify(await index(tab))).not.toContain("made-up-first-key");
      expect(await invoke(tab, "secrets/rights/give", "press")).toMatchObject({ ok: false });
    });
});
