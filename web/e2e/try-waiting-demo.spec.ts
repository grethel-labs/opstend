// "Try version … in a sandbox" for a waiting version of a built-in service, up to the sandbox that
// runs. The server keeps such a version as a draft entry of its own, with nothing waiting inside it.
// The demo looks into no source, so the look's answer is played here; wizard, job and sandbox are the
// demo's own.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: "ignoreErrors" }); });

test("a waiting version of a built-in service is tried in a sandbox that runs", async ({ page }) => {
  // Before the first page: its own first request would make a second demo session beside this one.
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  const made = `whoami-try-${Date.now() % 100000}-${test.info().parallelIndex}`; // workers share the demo
  const builtin = (await (await page.request.get("/api/catalog/whoami/yaml")).json()).adapter_yaml as string;
  const newer = builtin.replace(/^id: .*$/m, `id: ${made}`).replace(/^version: .*$/m, 'version: "9.0.0"')
    .replace(/^name: .*$/m, `name: Tried ${made}`).replace(/^program:.*\n( .*\n)*/m, ""); // a tile of its own: the demo is shared
  const imported = await page.request.post("/api/catalog/import", { headers, data: { adapter_yaml: newer } });
  expect(await imported.json()).toEqual({ saved: made, problems: [], pending: null });

  const waiting = { version: "9.0.0", status: "waits", reasons: [], items: [
    { adapter: "whoami", version: "9.0.0", status: "waits", key: "found/whoami@a", reasons: [] } ] };
  await page.route("**/api/apps/programs/whoami", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...(await answer.json()), waiting } });
  });
  await page.route("**/api/catalog/published/take", (route) => route.fulfill({ json: { saved: made, pending: null } }));

  await page.goto("/#/apps/program/whoami");
  await page.getByTestId("waiting-item").getByRole("button", { name: "Try version 9.0.0 in a sandbox" }).click();
  await expect(page).toHaveURL(new RegExp(`install/${made}$`));
  await page.locator('[name="app-id"]').fill(made);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Start the sandbox" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click(); // the demo's own job
  await expect.poll(async () => ((await (await page.request.get("/api/workloads")).json()) as { id: string; state: string }[])
    .find((w) => w.id === `${made}-sbx`)?.state, { timeout: 30_000 }).toBe("testing"); // a sandbox that runs
});
