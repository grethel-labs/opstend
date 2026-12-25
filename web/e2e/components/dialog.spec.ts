import { expect, test, type Page } from "@playwright/test";
import { sticksOut, violations } from "../pages";
import { at, find, hold, invoke, note, open, press } from "./parts";

declare const page: NonNullable<Window["page"]>; // in the browser

async function sheet(tab: Page) {
  await open(tab);
  await tab.getByRole("button", { name: "Restart", exact: true }).click();
  const dialog = tab.getByRole("dialog", { name: "Restart the broker" });
  await expect(dialog).toBeVisible();
  return dialog;
}

/** The sheet, opened while time stands still: `leave` takes the kind from `data-enter`, which a
 * timer removes after 600 ms, so a slow machine would find it gone. */
async function heldSheet(tab: Page) {
  await open(tab);
  await hold(tab);
  await press(tab, "buttons/primary");
  const dialog = tab.getByRole("dialog", { name: "Restart the broker" });
  await expect(dialog).toBeVisible();
  return dialog;
}

test("it is a branch of the page while it is open, and gone after", async ({ page: tab }) => {
  await open(tab);
  expect(await find(tab, "restart")).toBeUndefined();
  const dialog = await sheet(tab);
  expect(await tab.evaluate(() => page.index({ under: "restart" }).map((e) => e.id))).toEqual(["restart", "restart/why", "restart/cancel", "restart/go"]);
  expect(await invoke(tab, "restart/go", "press")).toMatchObject({ ok: false });
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  await expect.poll(() => find(tab, "restart")).toBeUndefined();
});

test("Escape closes it and gives the focus back; it opens again; a person can press", async ({ page: tab }) => {
  const dialog = await sheet(tab);
  await tab.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(tab.getByRole("button", { name: "Restart", exact: true })).toBeFocused();
  await tab.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Restart now" }).click();
  await expect(note(tab)).toHaveText("restarted");
  await expect(dialog).toBeHidden();
});

test("opened again while it goes out, it stays", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "no-preference" });
  const dialog = await heldSheet(tab);
  await press(tab, "restart/cancel");
  await expect(tab.locator("dialog[data-leave]")).toHaveCount(1);
  await press(tab, "buttons/primary");
  await expect(dialog).toBeVisible();
  await tab.clock.runFor(1000); // longer than going out takes
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveCSS("opacity", "1");
  await expect(tab.locator("dialog[data-leave]")).toHaveCount(0); // what goes out takes no clicks
});

test("closed, it is no dialog any more while it is seen going out, and the page takes keys at once", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "no-preference" });
  await heldSheet(tab);
  await press(tab, "restart/cancel");
  const going = tab.locator("dialog[data-leave]");
  await expect(going).toHaveCount(1);
  const seen = await going.evaluate((node: HTMLDialogElement) => {
    const field = document.querySelector<HTMLInputElement>('input[name="user"]')!;
    field.focus();
    return { leaves: node.dataset.leave, shown: getComputedStyle(node).display, open: node.open, hidden: node.ariaHidden, typed: document.activeElement === field };
  });
  expect(seen).toEqual({ leaves: "sheet", shown: "flex", open: false, hidden: "true", typed: true });
  await tab.clock.runFor(150);
  await expect(going).toHaveCount(0);
});

for (const [width, height] of [[1440, 900], [390, 844], [844, 390]])
  test(`opened far down the page it stands in the middle of the screen, on a phone at its lower edge (${width} px)`, async ({ page: tab }) => {
    await tab.setViewportSize({ width, height });
    await tab.emulateMedia({ reducedMotion: "reduce" });
    await open(tab);
    await tab.evaluate(() => window.scrollTo(0, 1500));
    expect(await tab.evaluate(() => window.scrollY)).toBeGreaterThan(1000);
    await tab.evaluate(() => page.invoke("buttons/primary", "restart"));
    const dialog = tab.getByRole("dialog");
    await expect(dialog).toBeInViewport({ ratio: 1 });
    const box = (await dialog.boundingBox())!;
    const [above, below] = [box.y, height - box.y - box.height];
    if (width < 700) expect(Math.abs(below)).toBeLessThanOrEqual(1);
    else expect(Math.abs(above - below)).toBeLessThanOrEqual(2);
  });

for (const scheme of ["light", "dark"] as const)
  test(`no accessibility violations (${scheme})`, async ({ page: tab }) => {
    await tab.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await sheet(tab);
    expect(await violations(tab)).toEqual([]);
  });

test("on a phone it comes from below, its body scrolls and its buttons stay in sight", async ({ page: tab }) => {
  await tab.setViewportSize({ width: 390, height: 360 });
  await tab.emulateMedia({ reducedMotion: "reduce" });
  const dialog = await sheet(tab);
  await dialog.locator(".body").evaluate((body) => { const tall = document.createElement("p"); tall.style.height = "900px"; body.append(tall); });
  await expect(at(tab, "restart").locator(".pen path").first()).toBeAttached();
  expect((await sticksOut(tab))).toEqual({ overflow: 0, out: [] });
  const box = (await dialog.boundingBox())!;
  expect(Math.abs(box.y + box.height - 360)).toBeLessThanOrEqual(1);
  expect(box.width).toBe(390);
  expect(box.height).toBeLessThanOrEqual(360 * 0.88 + 1);
  await expect(dialog.getByRole("button", { name: "Restart now" })).toBeInViewport({ ratio: 1 });
  expect((await dialog.getByRole("button", { name: "Restart now" }).boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
});

test("in forced colours it has a border", async ({ page: tab, browserName }) => {
  test.skip(browserName === "webkit", "WebKit has no forced colours");
  await tab.emulateMedia({ forcedColors: "active" });
  const dialog = await sheet(tab);
  await expect(dialog).toHaveCSS("border-top-width", "1px");
  await expect(at(tab, "restart").locator(".pen")).toHaveCount(0);
});

test("open longer than it took to come in, it still goes out as a sheet", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "no-preference" });
  await heldSheet(tab);
  await tab.clock.runFor(1000); // long past the time after which `data-enter` is taken off
  await expect(tab.locator("dialog[data-enter]")).toHaveCount(0);
  await press(tab, "restart/cancel");
  const going = tab.locator("dialog[data-leave]");
  await expect(going).toHaveAttribute("data-leave", "sheet");
  await expect(going).toHaveCSS("animation-name", "look-sheet-out");
});
