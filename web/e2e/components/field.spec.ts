import { expect, test } from "@playwright/test";
import { at, drawn, everyPart, find, invoke, open } from "./parts";

declare const page: NonNullable<Window["page"]>; // in the browser
const ids = ["user", "host", "port", "password", "key", "off", "level", "open"].map((n) => `fields/${n}`);
everyPart("fields", ids, ids);

test("typing marks the field as edited, taking it back takes the mark away", async ({ page: tab }) => {
  await open(tab);
  await expect(drawn(tab, "fields/user")).toBeAttached();
  const user = tab.getByRole("textbox", { name: "User name", exact: true });
  await expect(user).toHaveAccessibleDescription("Sensors sign in with it.");
  await user.fill("garden");
  expect(await find(tab, "fields/user")).toMatchObject({ value: "garden", marks: ["edited"] });
  await expect(at(tab, "fields/user").locator("> .mark-under")).toBeAttached();
  await user.fill("mqtt");
  await expect.poll(() => find(tab, "fields/user").then((e) => e!.marks)).toEqual([]);
});

test("what is missing or wrong is said beside the field, read out with it, and marked", async ({ page: tab }) => {
  await open(tab);
  const user = tab.getByRole("textbox", { name: "User name", exact: true });
  await user.fill("");
  await expect(tab.locator(".field-why").first()).toHaveText("The user name is needed.");
  await expect(user).toHaveAccessibleDescription(/The user name is needed\./);
  expect(await find(tab, "fields/user")).toMatchObject({ state: "empty", marks: ["missing", "edited"] });
  const port = tab.getByRole("spinbutton", { name: "Port", exact: true });
  await port.fill("70000");
  await expect(port).toHaveAttribute("aria-invalid", "true");
  expect((await find(tab, "fields/port"))!.marks).toEqual(["problem", "edited"]);
});

test("set types like a person, and only what fits", async ({ page: tab }) => {
  await open(tab);
  expect(await invoke(tab, "fields/user", "set", "shed")).toEqual({ ok: true });
  await expect(tab.getByRole("textbox", { name: "User name", exact: true })).toHaveValue("shed");
  expect(await invoke(tab, "fields/port", "set", "many")).toEqual({ ok: false, reason: "Give a number." });
  expect(await invoke(tab, "fields/user", "set", { a: 1 })).toEqual({ ok: false, reason: "Give a text." });
  expect(await invoke(tab, "fields/off", "set", "x")).toEqual({ ok: false, reason: "Set by the network." });
  expect((await find(tab, "fields/host"))!.actions).toEqual([]);
});

test("a password or a key never enters the index and only a person types it", async ({ page: tab }) => {
  await open(tab);
  await tab.getByLabel("Password", { exact: true }).fill("made-up-secret");
  await expect(tab.getByLabel("Private key")).toHaveValue("made-up-secret");
  expect(JSON.stringify(await tab.evaluate(() => page.index({ under: "fields" })))).not.toContain("made-up-secret");
  for (const id of ["fields/password", "fields/key"]) {
    expect((await find(tab, id))!.value, id).toBeUndefined();
    expect(await invoke(tab, id, "type-secret", "x")).toEqual({ ok: false, reason: "Only you can see, type or hand out a secret." });
    await expect(at(tab, id).locator("input, textarea")).toHaveAttribute("data-zorec-private", "");
  }
});

test("a menu and a box to tick: by keyboard, by finger and from the index", async ({ page: tab }) => {
  await open(tab);
  await tab.getByRole("combobox", { name: "Log level" }).selectOption("debug");
  expect(await find(tab, "fields/level")).toMatchObject({ value: "Everything", marks: ["edited"] });
  expect(await invoke(tab, "fields/level", "select", "off")).toEqual({ ok: false, reason: "That is not one of the choices." });
  expect(await invoke(tab, "fields/level", "select", "info")).toEqual({ ok: true });
  const tick = tab.getByRole("checkbox", { name: "Allow clients without a password" });
  await tick.focus();
  await tab.keyboard.press("Space");
  await expect(tick).toBeChecked();
  await at(tab, "fields/open").click();
  await expect(tick).not.toBeChecked();
  expect(await invoke(tab, "fields/open", "set", true)).toEqual({ ok: true });
  expect((await find(tab, "fields/open"))!.value).toBe("true");
  expect(await invoke(tab, "fields/open", "set", "perhaps")).toMatchObject({ ok: false });
});

test("a click on the drawn box reaches the checkbox under it", async ({ page: tab }) => {
  await open(tab);
  const box = tab.getByRole("checkbox", { name: "Allow clients without a password" });
  await box.scrollIntoViewIfNeeded();
  const at = (await box.boundingBox())!;
  await tab.mouse.click(at.x + at.width / 2, at.y + at.height / 2);
  await expect(box).toBeChecked();
  expect(await box.evaluate((input) => {
    const r = input.getBoundingClientRect();
    return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === input;
  })).toBe(true);
});
