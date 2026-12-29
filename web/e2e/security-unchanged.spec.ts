// The security page asks with the tag of what it shows; while nothing changed the server
// answers 304 and the page stays as it is, with the offline copy untouched.
import { expect, test } from "@playwright/test";
import { doorTo } from "./door";

type Seen = { asked: string | null; status: number };

test("an unchanged answer is not sent again, and the page and its offline copy stay", async ({ page, baseURL }) => {
  test.setTimeout(90_000);
  // What the page itself asked and got: behind the worker, not every engine reports it outside.
  await page.addInitScript(() => {
    const seen: Seen[] = [];
    const plain = window.fetch.bind(window);
    Object.assign(window, { seen });
    window.fetch = async (input, init) => {
      const answer = await plain(input, init);
      if (input === "/api/security") seen.push({ asked: new Headers(init?.headers).get("if-none-match"), status: answer.status });
      return answer;
    };
  });
  const seen = () => page.evaluate(() => (window as unknown as { seen: Seen[] }).seen);
  const finding = page.getByText("GHSA-demo-0001-kuma").first();
  const way = await doorTo(new URL(baseURL!));
  await page.goto(`${way.address}/#/security`);
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect.poll(async () => (await seen()).some((s) => s.status === 304), { timeout: 60_000 }).toBe(true);
  expect((await seen())[0]).toEqual({ asked: null, status: 200 });
  await expect(finding).toBeVisible();

  await way.close();
  await page.reload();
  await expect(page.getByText("Offline: you are seeing the last loaded state.")).toBeVisible();
  await expect(finding).toBeVisible();
});
