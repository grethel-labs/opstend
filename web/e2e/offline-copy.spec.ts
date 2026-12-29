// The offline copy in a real browser: the pages still read without a connection, and
// signing out leaves nothing of them behind.
import { connect, createServer, type AddressInfo, type Socket } from "node:net";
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

/** The demo behind an address of its own, which can be taken away. */
async function doorTo(server: URL) {
  const open = new Set<Socket>();
  const door = createServer((from) => {
    const to = connect(Number(server.port), server.hostname);
    for (const end of [from, to]) {
      open.add(end);
      end.on("error", () => end.destroy());
      end.on("close", () => open.delete(end));
    }
    from.pipe(to).pipe(from);
  });
  await new Promise<void>((ready) => door.listen(0, "127.0.0.1", ready));
  return {
    address: `http://127.0.0.1:${(door.address() as AddressInfo).port}`,
    close: () =>
      new Promise<void>((done) => {
        door.close(() => done());
        for (const end of open) end.destroy();
      }),
  };
}

/** A page the worker serves, with the security page read through it. */
async function read(page: Page, from = "") {
  await page.goto(`${from}/#/security`);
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

test("without a connection the last page is still there", async ({ page, baseURL }) => {
  // A server that really goes away: the browsers' own "offline" switch does not reach the
  // worker's requests in every engine.
  const way = await doorTo(new URL(baseURL!));
  await read(page, way.address);
  await way.close();
  await page.reload();
  await expect(page.getByText("Offline: you are seeing the last loaded state.")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
});

test("no answer of the API is left to the browser's own cache", async ({ page }) => {
  // That cache is on disk and does not end with the session.
  await page.addInitScript(() => {
    const seen: string[] = [];
    const plain = window.fetch.bind(window);
    Object.assign(window, { seen });
    window.fetch = (input, init) => {
      if (String(input).startsWith("/api/")) seen.push(`${init?.cache} ${input}`);
      return plain(input, init);
    };
  });
  const seen = () => page.evaluate(() => (window as unknown as { seen: string[] }).seen);
  await page.goto("/#/security");
  await expect.poll(async () => (await seen()).some((s) => s.endsWith(" /api/security"))).toBe(true);
  expect((await seen()).filter((s) => !s.startsWith("no-store "))).toEqual([]);
});
