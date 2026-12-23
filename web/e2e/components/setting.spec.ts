import { expect, test } from "@playwright/test";
import { at, everyPart, find, invoke, open } from "./parts";

declare const page: NonNullable<Window["page"]>; // in the browser
const typed = ["user", "port", "names", "open", "level", "fixed", "days", "how", "when", "at"].map((n) => `settings/${n}`);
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

test("a list with choices is ticked, in the order of the choices, and takes only those", async ({ page: tab }) => {
  await open(tab);
  const days = at(tab, "settings/days");
  await days.getByRole("checkbox", { name: "Wednesday" }).check();
  expect((await find(tab, "settings/days"))!.value).toBe("Monday, Wednesday");
  expect(await invoke(tab, "settings/days", "set", ["tue", "mon"])).toEqual({ ok: true });
  expect((await find(tab, "settings/days"))!.value).toBe("Monday, Tuesday");
  await expect(days.getByRole("checkbox", { name: "Tuesday" })).toBeChecked();
  expect(await invoke(tab, "settings/days", "set", ["sun"])).toMatchObject({ ok: false });
});

test("a choice can be chips or a list with a sentence for each, and time has its own box", async ({ page: tab }) => {
  await open(tab);
  const how = at(tab, "settings/how").getByRole("group", { name: "How much it does" });
  await expect(how.getByRole("button", { name: "Information" })).toHaveAttribute("aria-pressed", "true");
  await how.getByRole("button", { name: "Everything" }).click();
  expect((await find(tab, "settings/how"))!.value).toBe("Everything");
  const when = at(tab, "settings/when").getByRole("radiogroup", { name: "When it runs" });
  await expect(when.getByText("It does not wait.")).toBeVisible();
  await when.getByRole("radio", { name: /At once/ }).check();
  expect((await find(tab, "settings/when"))!.value).toBe("At once");
  await expect(tab.getByLabel("Begins at")).toHaveAttribute("type", "time");
});
