import { expect, test } from "@playwright/test";
import { at, drawn, everyPart, find, invoke, note, open } from "./parts";

const ids = ["hosts", "updates", "runs-on", "state", "memory-40", "memory-80", "memory-95"].map((n) => `facts/${n}`);
everyPart("facts", ids, ["facts/hosts"]);

test("a fact is a name with its value, for people and in the index", async ({ page }) => {
  await open(page);
  await expect(at(page, "facts/runs-on").locator("dt")).toHaveText("Runs on");
  await expect(at(page, "facts/runs-on").locator("dd")).toHaveText("pi-sensor");
  expect(await find(page, "facts/state")).toMatchObject({ kind: "fact", value: "In order", state: "ok" });
  await at(page, "facts/hosts").scrollIntoViewIfNeeded();
  await expect(drawn(page, "facts/hosts")).toBeAttached();
});

test("a number that leads to more opens by click, by Enter and from the index", async ({ page }) => {
  await open(page);
  const hosts = page.getByRole("link", { name: /Hosts/ });
  await hosts.focus();
  await page.keyboard.press("Enter");
  await expect(note(page)).toHaveText("hosts opened");
  expect(await find(page, "facts/hosts")).toMatchObject({ kind: "link", value: "5", actions: [{ name: "open", effect: "look" }] });
  expect(await invoke(page, "facts/hosts", "open")).toEqual({ ok: true });
  expect((await find(page, "facts/updates"))!.actions).toEqual([]);
});

test("a state has a word and a sign, a meter says how full it is", async ({ page }) => {
  await open(page);
  const signs = await at(page, "facts").locator(".row .pill").evaluateAll((all) => all.map((p) => getComputedStyle(p, "::before").content.split("/")[0].trim()));
  expect(new Set(signs.slice(0, 4)).size, "each tone has a sign of its own").toBe(4);
  await expect(page.getByRole("meter", { name: "Memory 80" })).toHaveAttribute("aria-valuenow", "80");
  expect(await Promise.all([40, 80, 95].map((n) => find(page, `facts/memory-${n}`).then((e) => e!.state)))).toEqual(["ok", "warning", "problem"]);
});
