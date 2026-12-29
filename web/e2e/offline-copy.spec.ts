// The offline copy in a real browser: the pages still read without a connection, and
// signing out leaves nothing of them behind.
import { expect, type Page, test } from "@playwright/test";

const stored = (page: Page) =>
  page.evaluate(async () => {
    const out: string[] = [];
    for (const name of await caches.keys()) {
      for (const request of await (await caches.open(name)).keys()) {
        const { pathname } = new URL(request.url);
        if (pathname.startsWith("/api/")) out.push(pathname);
      }
    }
    return out.sort();
  });

/** A page the worker serves, with the security page read through it. */
async function read(page: Page) {
  await page.goto("/#/security");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect.poll(() => stored(page)).toEqual(expect.arrayContaining(["/api/security", "/api/session"]));
}

test("signing out leaves no answer of the offline copy", async ({ page }) => {
  await read(page);
  await page.evaluate(async () => {
    const { csrf } = await (await fetch("/api/session")).json();
    await fetch("/api/session", { method: "DELETE", headers: { "x-csrf-token": csrf } });
  });
  expect(await stored(page)).toEqual([]);
});

test("a session that ran out leaves no answer of the offline copy", async ({ page, context }) => {
  await read(page);
  await context.clearCookies();
  await page.evaluate(() => fetch("/api/overview"));
  await expect.poll(() => stored(page)).toEqual([]);
});

test("without a connection the last page is still there", async ({ page, context }) => {
  await read(page);
  await context.setOffline(true);
  await page.reload();
  await expect(page.getByText("Offline: you are seeing the last loaded state.")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
});
