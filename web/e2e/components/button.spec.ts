import { expect, test } from "@playwright/test";
import { at, drawn, everyPart, find, invoke, note, open } from "./parts";

const ids = ["plain", "primary", "danger", "quiet", "small", "icon", "off", "busy", "approve", "link"].map((n) => `buttons/${n}`);
everyPart("buttons", [...ids, "buttons/inside", "buttons/outside"], ids);

test("a button works by mouse, keyboard and from the index, and is drawn by hand", async ({ page }) => {
  await open(page);
  await expect(drawn(page, "buttons/plain")).toBeAttached();
  await page.getByRole("button", { name: "Look closer" }).click();
  await expect(note(page)).toHaveText("looked");
  await at(page, "buttons/quiet").focus();
  await page.keyboard.press("Enter");
  await expect(note(page)).toHaveText("hidden");
  await page.keyboard.press("Tab");
  await expect(at(page, "buttons/small")).toBeFocused();
  await page.keyboard.press("Space");
  await expect(note(page)).toHaveText("small");
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(note(page)).toHaveText("closed");
  expect(await invoke(page, "buttons/plain", "press")).toEqual({ ok: true });
  await expect(note(page)).toHaveText("looked");
});

test("a change stops at its confirmation; a person's button and one that is off are refused", async ({ page }) => {
  await open(page);
  expect((await find(page, "buttons/primary"))!.actions).toEqual([{ name: "restart", effect: "change" }]);
  expect(await invoke(page, "buttons/primary", "restart")).toEqual({ ok: true, waits: "confirmation" });
  await expect(page.getByRole("dialog", { name: "Restart the broker" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toBeHidden();
  expect(await invoke(page, "buttons/approve", "press")).toEqual({ ok: false, reason: "Only you can approve or reject this." });
  expect(await invoke(page, "buttons/off", "press")).toEqual({ ok: false, reason: "The machine is switched off." });
  await expect(page.getByRole("button", { name: "Move", exact: true })).toBeDisabled();
  expect((await find(page, "buttons/busy"))!.state).toBe("busy");
});

test("links go where they say, one to the outside opens apart", async ({ page }) => {
  await open(page);
  await expect(at(page, "buttons/outside")).toHaveAttribute("rel", "noopener noreferrer");
  await expect(at(page, "buttons/outside")).toHaveAttribute("target", "_blank");
  expect(await invoke(page, "buttons/link", "open")).toEqual({ ok: true });
  await expect(page).toHaveURL(/#\/jobs$/);
});

test("with a mouse a pressed button gives way and only by its scale", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await open(page);
  expect(await at(page, "buttons/plain").evaluate((b) => getComputedStyle(b).transitionProperty)).toBe("scale");
});

test("an outline goes with its element at once, before it is drawn anew", async ({ page }) => {
  await open(page);
  await expect(drawn(page, "buttons/plain")).toBeAttached();
  const over = await at(page, "buttons/plain").evaluate((b) => {
    b.style.width = "60px"; b.style.minWidth = "0";
    return b.querySelector(".pen")!.getBoundingClientRect().right - b.getBoundingClientRect().right
      + Math.max(...[...b.querySelectorAll(".pen path")].map((p) => p.getBoundingClientRect().right - b.getBoundingClientRect().right));
  });
  expect(over).toBeLessThanOrEqual(4);
});
