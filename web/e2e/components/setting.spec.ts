import { expect, test } from "@playwright/test";
import { at, everyPart, find, invoke, open } from "./parts";

declare const page: NonNullable<Window["page"]>; // in the browser
const typed = ["user", "port", "names", "open", "level", "fixed"].map((n) => `settings/${n}`);
everyPart("settings", [...typed, "settings/password", "settings/token"], typed);

test("every type is set from the index as a draft and marked as edited, nothing else happens", async ({ page: tab }) => {
  await open(tab);
  const calls: string[] = [];
  tab.on("request", (r) => { if (r.method() !== "GET") calls.push(r.url()); });
  for (const [id, value, shown] of [["user", "shed", "shed"], ["port", 1884, "1884"], ["names", ["a.example", "b.example"], "a.example, b.example"], ["open", true, "true"], ["level", "debug", "Everything"]] as const) {
    expect(await invoke(tab, `settings/${id}`, "set", value), id).toEqual({ ok: true });
    expect(await find(tab, `settings/${id}`), id).toMatchObject({ kind: "setting", value: shown, marks: ["edited"], actions: [{ name: "set", effect: "draft" }] });
  }
  expect(calls).toEqual([]);
  await expect(tab.getByRole("region", { name: "Unsaved changes" })).toContainText("5 changes, not saved");
  for (const [id, value] of [["port", "many"], ["names", "one text"], ["open", "perhaps"], ["level", "loud"], ["fixed", "/tmp"]] as const)
    expect(await invoke(tab, `settings/${id}`, "set", value), id).toMatchObject({ ok: false });
});

test("its label belongs to the native control, by keyboard too", async ({ page: tab }) => {
  await open(tab);
  await expect(tab.getByLabel("User name for clients")).toHaveAccessibleDescription("Sensors and applications sign in with it.");
  await tab.getByLabel("Public names").fill("one.example\ntwo.example");
  expect((await find(tab, "settings/names"))!.value).toBe("one.example, two.example");
  await tab.getByRole("checkbox", { name: "Clients without a password", exact: true }).press("Space");
  expect((await find(tab, "settings/open"))!.value).toBe("true");
  await expect(tab.getByLabel("Folder")).toBeDisabled();
});

test("of a secret the index has the name and when it was changed, and only a person sets it", async ({ page: tab }) => {
  await open(tab);
  const branch = await tab.evaluate(() => page.index({ under: "settings/password" }));
  expect(branch[0]).toMatchObject({ kind: "secret", name: "Password for clients", actions: [{ name: "type-secret", effect: "draft" }] });
  expect(branch[0].value).toBeUndefined();
  expect(branch.find((e) => e.id === "settings/password/changed")!.value).toMatch(/2026/);
  expect((await find(tab, "settings/token"))!.state).toBe("empty");
  expect(await invoke(tab, "settings/password", "type-secret", "x")).toMatchObject({ ok: false });
  expect(await invoke(tab, "settings/password/change", "press")).toMatchObject({ ok: false });
  await expect(at(tab, "settings/password").getByRole("img", { name: "hidden" })).toBeVisible();
});
