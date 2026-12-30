import { expect, test, type Page } from "@playwright/test";
import { approveChange, settled, sticksOut } from "./pages";
import { overview } from "./shop-fixtures";

// Settings change by a job. The pages did not change for it: the preview opens in one place
// (`WaitingChange`), and a page says "Saved" only once the job has run. What the tests change goes
// back after each of them, also after one that failed: the demo is shared with the other files,
// and with the second try of the same test. Files run side by side, and a job replaces the one that
// waits for the same settings: the approval of the earlier one is then refused. So every test that
// makes a job for the automation settings or the notifications stands in this one.
test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser
const WAITS = "Not changed yet: the job waits under Jobs.";
const read = async (page: Page, path: string) => (await page.request.get(path)).json();
const policy = (page: Page) => read(page, "/api/policy");
const updateRule = (page: Page) => read(page, "/api/apps/update-default");
const saveBand = (page: Page) => page.getByRole("region", { name: "Unsaved changes" });
const APP = "kuma"; // its update rule uses the same form as the fleet's
const appRule = async (page: Page) => { const { policy: updates, options } = await read(page, `/api/workloads/${APP}/updates`); return { updates, options }; };
const sender = async (page: Page) => { const { enabled, topic } = await read(page, "/api/notifications"); return { enabled, topic }; };
const topicNow = async (page: Page) => (await sender(page)).topic;

let before: { policy: Awaited<ReturnType<typeof policy>>; rule: Awaited<ReturnType<typeof updateRule>>; sender: Awaited<ReturnType<typeof sender>>; app: Awaited<ReturnType<typeof appRule>> };
test.beforeEach(async ({ page }) => {
  await page.request.get("/api/session"); // the demo signs in with it
  before = { policy: await policy(page), rule: await updateRule(page), sender: await sender(page), app: await appRule(page) };
});
/** Changes something without the page: sends it and, where that only prepares a job, approves it. */
async function change(page: Page, method: "PUT" | "POST", path: string, data: unknown) {
  const headers = { "x-csrf-token": (await read(page, "/api/session")).csrf };
  const made = await page.request.fetch(path, { method, headers, data });
  expect(made.ok()).toBe(true);
  const answer = await made.json();
  const job = answer.job ?? answer;
  if (!job.fingerprint) return; // it held at once
  expect((await page.request.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } })).ok()).toBe(true);
  await expect.poll(async () => (await read(page, `/api/jobs/${job.id}`)).job.state).toBe("succeeded");
}
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" }); // a page may still be fetching through one
  const { policy: rules, options } = before.rule;
  await change(page, "PUT", "/api/policy", before.policy);
  await change(page, "PUT", "/api/apps/update-default", { policy: rules, options });
  if (JSON.stringify(await appRule(page)) !== JSON.stringify(before.app)) await change(page, "PUT", `/api/workloads/${APP}/update-policy`, before.app);
  const { enabled, topic } = before.sender;
  if (JSON.stringify(await sender(page)) !== JSON.stringify(before.sender)) await change(page, "POST", "/api/settings/changes", { changes: { "notifications/enabled": enabled, "notifications/topic": topic } });
  expect({ policy: await policy(page), rule: await updateRule(page), sender: await sender(page), app: await appRule(page) }).toEqual(before);
});

test("a duration is a draft, shown before it holds, and saved once approved", async ({ page }) => {
  await settled(page, "/settings?tab=automation");
  const sent: unknown[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/api/settings/changes")) sent.push(r.postDataJSON().changes); });
  const field = page.getByLabel("Duration (minutes)");
  await field.fill("90");
  await saveBand(page).getByRole("button", { name: "Discard" }).click();
  await expect(field).toHaveValue(String(before.policy.window.duration_minutes));
  await field.fill("120");
  await expect(saveBand(page)).toContainText("1 change, not saved");
  expect(sent).toEqual([]);
  await saveBand(page).getByRole("button", { name: "Save", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(`${before.policy.window.duration_minutes} → 120`);
  expect(sent).toEqual([{ "automation/window/duration": 120 }]);
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  expect((await policy(page)).window.duration_minutes).toBe(before.policy.window.duration_minutes);
  await approveChange(page, "→ 120");
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Duration (minutes)")).toHaveValue("120");
});

test("the kill switch goes on at once; closing the preview for off leaves it on", async ({ page }) => {
  await settled(page, "/settings?tab=automation");
  const state = page.locator('[data-el="automation/kill-switch"]');
  await expect(state).toContainText("Automation is active");
  await page.getByRole("button", { name: "Pause automation now" }).click();
  await expect(state).toContainText("Automation is paused");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect((await policy(page)).kill_switch).toBe(true);
  await page.getByRole("button", { name: "Resume automation" }).click();
  await expect(page.getByRole("dialog")).toContainText("yes → no");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(WAITS)).toBeVisible();
  await expect(state).toContainText("Automation is paused");
  expect((await policy(page)).kill_switch).toBe(true);
  await page.getByRole("button", { name: "Resume automation" }).click();
  await approveChange(page, "yes → no");
  await expect(state).toContainText("Automation is active");
});

test("pausing keeps what was changed and not yet saved", async ({ page }) => {
  await settled(page, "/settings?tab=automation");
  await page.getByLabel("Duration (minutes)").fill("120");
  await page.getByRole("button", { name: "Pause automation now" }).click();
  await expect(page.locator('[data-el="automation/kill-switch"]')).toContainText("Automation is paused");
  await expect(page.getByLabel("Duration (minutes)")).toHaveValue("120");
  await expect(saveBand(page)).toContainText("1 change, not saved");
});

test("notifications say Saved only once the change holds", async ({ page }) => {
  await settled(page, "/settings?tab=notifications");
  const topic = page.locator('input[name="notifications-topic"]');
  await topic.fill("a-topic-of-this-test");
  const answered = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/settings/changes"));
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("→ a-topic-of-this-test");
  // The job itself, which everybody reads, shows only the beginning; its page the whole again.
  // The job of this Save: the demo is shared, and other files' settings jobs wait beside it.
  const made = await (await answered).json();
  const waiting = (await (await page.request.get("/api/jobs")).json()).find((j: { id: string }) => j.id === (made.job ?? made).id);
  expect(waiting.state).toBe("awaiting_approval");
  expect(JSON.stringify(waiting)).not.toContain("a-topic-of-this-test");
  expect(waiting.steps[0].effect).toContain("→ a-to…");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(WAITS)).toBeVisible();
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  expect(await topicNow(page)).toBe(before.sender.topic);
  await page.goto(`/#/jobs/${waiting.id}`);
  await expect(page.locator(".job-step")).toContainText("→ a-topic-of-this-test");
  await settled(page, "/settings?tab=notifications");
  // #1249: once, on a CI runner and on both attempts, "Save" never came after this: the box was
  // empty again. It could not be made to happen since, so what tells why is kept should it.
  const seen: string[] = [];
  page.on("pageerror", (error) => seen.push(`page error: ${error.message}`));
  page.on("requestfailed", (r) => seen.push(`failed: ${r.method()} ${new URL(r.url()).pathname} ${r.failure()?.errorText}`));
  page.on("response", (r) => { const path = new URL(r.url()).pathname; if (path.startsWith("/api/settings") || !r.ok()) seen.push(`${r.status()} ${path}`); });
  await topic.fill("a-topic-of-this-test");
  await topic.evaluate((box) => { box.dataset.filled = "yes"; });
  const save = page.getByRole("button", { name: "Save", exact: true });
  await expect(save).toBeVisible().catch(async (error) => {
    // Another box than the one typed into: the form was drawn anew. The same one: its draft was dropped.
    seen.push(`box: ${JSON.stringify(await topic.evaluate((box) => ({ value: (box as HTMLInputElement).value, same: box.dataset.filled === "yes", focused: box === document.activeElement })))}`);
    seen.push(`server: ${JSON.stringify(await topicNow(page))}`);
    await test.info().attach("what-happened", { body: seen.join("\n"), contentType: "text/plain" });
    console.log(seen.join("\n"));
    throw error;
  });
  await save.click();
  await approveChange(page, "→ a-topic-of-this-test");
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  expect(await topicNow(page)).toBe("a-topic-of-this-test");
  await topic.fill(before.sender.topic);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, "a-topic-of-this-test →");
});

test("notifications to the phone are set up and tested", async ({ page }) => {
  await page.goto("/#/settings?tab=notifications");
  await page.getByRole("button", { name: "Make a random one" }).click();
  await expect(page.locator('input[name="notifications-topic"]')).toHaveValue(/^opstend-[a-z0-9]{12}$/);
  await page.locator('input[name="notifications-enabled"]').check();
  await page.getByRole("button", { name: "Save and send a test" }).click();
  await approveChange(page, /Send notifications: no → yes/);
  await expect(page.getByText("Test message sent")).toBeVisible();
});

test("a job that does not end leaves the page with what holds, and the way to the job", async ({ page }) => {
  await page.clock.install();
  await settled(page, "/settings?tab=automation");
  const field = page.getByLabel("Duration (minutes)");
  await field.fill("120");
  await saveBand(page).getByRole("button", { name: "Save", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("→ 120");
  // The job never starts: the approval is answered here, and the server does not hear of it.
  let id = "";
  await page.route("**/api/jobs/*/approve", (r) => { id = r.request().url().split("/").at(-2)!; return r.fulfill({ json: { id } }); });
  await page.route("**/api/jobs/*", async (r) => {
    const { job, events } = await (await r.fetch()).json();
    return r.fulfill({ json: { job: { ...job, state: "scheduled" }, events } });
  });
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(dialog).toHaveCount(0);
  await page.clock.runFor(30_000);
  await expect(dialog).toHaveCount(0);
  await expect(async () => {
    await page.clock.runFor(5_000);
    await expect(dialog).toContainText("Approved, still running: see Jobs.", { timeout: 200 });
  }).toPass();
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  // Nothing holds yet: what was chosen stays a draft, and the band says why.
  await expect(saveBand(page)).toContainText("1 change, not saved");
  await expect(saveBand(page)).toContainText("Approved, still running: see Jobs.");
  await expect(field).toHaveValue("120");
  expect((await policy(page)).window.duration_minutes).toBe(before.policy.window.duration_minutes);
  await dialog.getByRole("link", { name: "To the job" }).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${id}$`));
});

for (const [ends, reason] of [["failed", `No connection to https://${"alongname".repeat(10)}.example <b>now</b>.`], ["succeeded", null]] as const) {
  test(`a job that ${ends} ${reason ? "leaves the page with the reason" : "gives no reason"}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    // The end of the job is made up; nothing is approved, and the job is rejected below.
    let id = "";
    const says = reason ? "A step failed. Nothing was changed." : "Done and confirmed by readback.";
    await page.route("**/api/jobs/*/approve", (r) => { id = r.request().url().split("/").at(-2)!; return r.fulfill({ json: { id } }); });
    await page.route("**/api/jobs/*", async (r) => {
      const answer = await (await r.fetch()).json();
      if (r.request().url().endsWith(`/${id}`)) {
        Object.assign(answer.job, { state: ends, message: says });
        Object.assign(answer.job.steps[0], { state: reason ? "failed" : "done", error: reason });
      }
      return r.fulfill({ json: answer });
    });
    await settled(page, "/settings?tab=notifications");
    await page.locator('input[name="notifications-topic"]').fill("a-topic-that-fails");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Approve and run" }).click();
    if (reason) {
      await expect(page.getByText(`${says} ${reason}`)).toBeVisible(); // as text, with its angle brackets
      expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
      await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
    } else {
      await expect(page.getByText("Saved", { exact: true })).toBeVisible();
      await expect(page.getByText(says)).toHaveCount(0);
    }
    const headers = { "x-csrf-token": (await read(page, "/api/session")).csrf };
    expect((await page.request.post(`/api/jobs/${id}/reject`, { headers, data: { reason: "" } })).ok()).toBe(true);
  });
}

test("the whole values stand where a person approves, and never go to Zorec's model", async ({ page }) => {
  const TOPIC = "a-topic-for-people-only";
  const asked: string[] = [];
  await page.route("**/api/zorec/status", async (r) => {
    const res = await r.fetch();
    return r.fulfill({ response: res, json: { ...(await res.json()), share_typed: true } });
  });
  await page.goto("/#/jobs");
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  const made = await page.request.post("/api/settings/changes", { headers, data: { changes: { "notifications/topic": TOPIC } } });
  const job = await made.json();
  await page.route("**/api/zorec", (route) => {
    asked.push(route.request().postData() ?? "");
    return route.fulfill({ json: { text: "Look here.", source: "model", model: "m", provider: "p", seconds: 1, links: [], ui: [], actions: [{ title: "Change settings", action: "", tool: "prepare_setting", params: {}, preview: "Topic" }] } });
  });
  await page.route("**/api/zorec/prepare", (r) => r.fulfill({ json: job }));
  const ask = async () => {
    const earlier = asked.length;
    if (!(await page.locator("#zorec-q").isVisible())) await page.keyboard.press("Control+Shift+K");
    await page.locator("#zorec-q").fill("What is this?");
    await page.locator("#zorec-q").press("Enter");
    await expect.poll(() => asked.length).toBe(earlier + 1);
  };
  await settled(page, `/jobs/${job.id}`);
  await expect(page.locator(".job-step")).toContainText(TOPIC);
  await ask();
  await page.getByTestId("zorec-offer").getByRole("button").click();
  const card = page.getByTestId("zorec-job");
  await expect(card).toContainText(TOPIC);
  await ask(); // now with the card in the conversation
  expect(asked.join()).toContain(`/jobs/${job.id}`);
  expect(asked.join()).not.toContain(TOPIC);
  await settled(page, "/jobs");
  await page.locator(`[data-el="jobs/${job.id}/run"]`).click();
  await expect(page.getByTestId("start-dialog")).toContainText(TOPIC);
  await page.request.post(`/api/jobs/${job.id}/reject`, { headers, data: { reason: "" } });
});

/** The form of an update rule: the fleet's on the applications page, or one application's own. */
function ruleForm(page: Page, id = "update-default") {
  const band = page.locator(`[data-el="${id}/band"]`);
  return { rule: page.locator(`[data-el="${id}/rule"]`).getByRole("combobox"), band, save: band.getByRole("button", { name: "Save", exact: true }) };
}
/** Chooses an update rule and saves it: the preview of its job is what asks. */
async function saveRule(page: Page, to: string, id?: string) {
  const { rule, save } = ruleForm(page, id);
  await rule.selectOption(to);
  await save.click();
}

const lookHours = async (page: Page) => (await read(page, "/api/catalog/look")).interval_hours as number | null;

// No page asks by itself and then changes a setting. The rule for where the two meet is kept on a
// question of a page that is open while a job of the demo server is prepared: discarding an
// instance, whose call is answered here with a real change of the look schedule.
test("where a page asks first by itself, the preview stands above its question", async ({ page }) => {
  const was = await lookHours(page);
  const to = was === 12 ? 8 : 12;
  const planned = structuredClone(overview);
  const who = planned.programs.find((p) => p.id === "whoami")!.instances[0];
  Object.assign(who, { state: "draft", checks_passed: false, job: { id: "j-x", state: "failed", title: "Install" } });
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: planned }));
  await page.route("**/api/workloads/who/discard", async (route) => {
    const headers = { ...route.request().headers(), "content-type": "application/json" };
    const response = await route.fetch({ url: new URL("/api/catalog/look", route.request().url()).href, method: "PUT", headers, postData: JSON.stringify({ interval_hours: to }) });
    await route.fulfill({ response });
  });
  await settled(page, "/apps");
  const preview = page.getByRole("dialog", { name: "Change settings" });
  await page.locator('[data-el="shop/whoami/discard"]').click();
  const asking = page.getByRole("dialog").filter({ has: page.locator('[data-el="shop-confirm/yes"]') });
  const yes = page.locator('[data-el="shop-confirm/yes"]');
  await yes.click();
  await preview.getByRole("button", { name: "Cancel" }).click(); // a click only lands on what is on top
  await expect(asking).toContainText(WAITS);
  expect(await lookHours(page)).toBe(was);
  await yes.click();
  await preview.getByRole("button", { name: "Approve and run" }).click();
  await expect(asking).toHaveCount(0);
  await expect.poll(() => lookHours(page)).toBe(to);
  await change(page, "PUT", "/api/catalog/look", { interval_hours: was });
});

for (const at of [
  { name: "the applications page", path: "/apps", id: "update-default", loads: "/api/apps/update-default", first: 1, rule: () => before.rule.policy },
  { name: "an application's page", path: `/apps/${APP}`, id: `versions/${APP}/rule`, loads: `/api/workloads/${APP}/updates`, first: 0, rule: () => before.app.updates },
]) {
  test(`what is chosen right after a save stays chosen when ${at.name} has loaded again`, async ({ page }) => {
    await settled(page, at.path);
    const { rule, band } = ruleForm(page, at.id);
    await expect(rule).toHaveValue(at.rule());
    // What the page loads about the rule after the save is held back until the next choice is made.
    // `first`: the save itself reads the fleet's rule once, for its answer; that one goes through.
    let loads = 0;
    let answer = () => {};
    const chosen = new Promise<void>((go) => { answer = go; });
    await page.route(`**${at.loads}`, async (r) => {
      if (r.request().method() === "GET" && ++loads > at.first) await chosen;
      await r.continue();
    });
    await saveRule(page, "off", at.id);
    await page.getByRole("dialog").getByRole("button", { name: "Approve and run" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(band).toHaveCount(0); // "off" holds: nothing is unsaved
    await expect(rule).toHaveValue("off");
    await rule.selectOption(at.rule());
    await expect(band).toBeVisible();
    const loaded = page.waitForResponse((r) => r.url().endsWith(at.loads) && r.request().method() === "GET");
    answer();
    await (await loaded).finished();
    await page.waitForLoadState("networkidle");
    await expect(rule).toHaveValue(at.rule());
    await expect(band).toContainText("Do not offer by itself →");
  });
}

test("an update rule that was not saved stays a draft, and what holds stays what it was", async ({ page }) => {
  await settled(page, "/apps");
  const { rule, band, save } = ruleForm(page);
  const stillDraft = async () => {
    await expect(rule).toHaveValue("off");
    await expect(band).toContainText("→ Do not offer by itself");
  };
  await saveRule(page, "off");
  await page.getByRole("dialog", { name: "Change settings" }).getByRole("button", { name: "Cancel" }).click();
  await expect(band).toContainText(WAITS);
  await stillDraft();
  await page.route("**/api/apps/update-default", (r) => r.request().method() === "PUT" ? r.fulfill({ status: 500, json: { detail: "It did not work." } }) : r.continue());
  await save.click();
  await expect(band).toContainText("It did not work.");
  await stillDraft();
  await band.getByRole("button", { name: "Discard" }).click();
  await expect(rule).toHaveValue(before.rule.policy);
  await expect(band).toHaveCount(0);
});

test("a rule somebody else changes meanwhile is shown, and the choice under way stays", async ({ page }) => {
  await settled(page, `/apps/${APP}`);
  const { rule, band } = ruleForm(page, `versions/${APP}/rule`);
  await rule.selectOption("off");
  await expect(band).not.toContainText("Always ask");
  await change(page, "PUT", `/api/workloads/${APP}/update-policy`, { updates: "ask", options: before.app.options });
  await expect(band).toContainText("Always ask → Do not offer by itself");
  await expect(rule).toHaveValue("off");
  await band.getByRole("button", { name: "Discard" }).click();
  await expect(rule).toHaveValue("ask");
  await expect(band).toHaveCount(0);
});

test("the sources of new services say Saved only once the job has run", async ({ page }) => {
  const { sources } = await read(page, "/api/catalog/sources");
  try {
    await settled(page, "/apps/sources");
    const part = page.getByTestId("catalog-sources");
    if (!(await part.getByRole("checkbox").first().isVisible())) await part.locator("summary").click();
    await part.getByRole("checkbox").first().uncheck();
    await part.getByRole("button", { name: "Save sources" }).click();
    const preview = page.getByRole("dialog", { name: "Change settings" });
    await expect(preview).toContainText("enabled: true → false");
    await expect(part.getByText("Saved.", { exact: true })).toHaveCount(0);
    expect((await read(page, "/api/catalog/sources")).sources).toEqual(sources);
    await approveChange(page, "enabled: true → false");
    await expect(part.getByText("Saved.", { exact: true })).toBeVisible();
    expect((await read(page, "/api/catalog/sources")).sources[0].enabled).toBe(false);
  } finally {
    await change(page, "PUT", "/api/catalog/sources", { sources });
  }
});

test("excluding a controller shows what follows above the page's own question", async ({ page }) => {
  const list: { id: string; name: string; value: boolean }[] = await read(page, "/api/settings/index");
  const id = list.find((s) => s.id.startsWith("cluster/controllers/") && s.value)!.id.split("/").at(-1)!;
  const { nodes } = await read(page, "/api/cluster");
  const name = nodes.find((n: { id: string }) => n.id === id).name;
  try {
    await settled(page, "/cluster");
    await page.getByRole("button", { name: `May ${name} be a controller?` }).click();
    const own = page.getByRole("dialog", { name: `Never let ${name} be a controller` });
    await own.getByRole("button", { name: "Apply" }).click();
    const preview = page.getByRole("dialog", { name: "Change settings" });
    await expect(preview).toContainText("May be a controller: yes → no");
    await preview.getByRole("button", { name: "Approve and run" }).click();
    await expect(own).toHaveCount(0); // it closes only when the call and what it reads after the job went well
    const after = (await read(page, "/api/cluster")).nodes.find((n: { id: string }) => n.id === id);
    expect(after.labels.voter).toBe("no");
  } finally {
    await change(page, "PUT", `/api/cluster/nodes/${id}/controller`, { may: true });
  }
});

test("the automation settings explain the category for system services, and careful offers its approvals", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await expect(page.locator('[data-el="automation/areas/system"]')).toContainText("such as the one for vulnerability data");
  const careful = page.locator('[data-el="automation/presets/careful"]');
  await expect(careful).toContainText("also before it sets up the system services for secrets and vulnerability data");
  await careful.click();
  await approveChange(page);
  await expect(page.getByTestId("system-approvals")).toContainText("System services wait for your approval");
  await page.locator('[data-el="automation/presets/balanced"]').click();
  await approveChange(page);
  await expect(page.getByTestId("system-approvals")).toHaveCount(0);
});

test("a save that made a job asks nothing, until something is changed again", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  const cooldown = page.getByLabel("Cooldown (min)");
  await cooldown.fill("139");
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  // "Cancel" leaves the job waiting under Jobs: it holds the value.
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Not changed yet: the job waits under Jobs.")).toBeVisible();
  await page.getByRole("link", { name: "OpsTend", exact: true }).first().click();
  await expect(page).toHaveURL(/#\/$/);
  await expect(page.getByRole("dialog", { name: "Leave this page?" })).toBeHidden();
  await page.goto("/#/settings?tab=automation");
  await page.getByLabel("Cooldown (min)").fill("141");
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await page.getByLabel("Cooldown (min)").fill("142");
  await page.getByRole("link", { name: "OpsTend", exact: true }).first().click();
  await expect(page.getByRole("dialog", { name: "Leave this page?" })).toBeVisible();
  // Withdraw only the jobs of this test; other files share the demo.
  const jobs = await (await page.request.get("/api/jobs")).json();
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  for (const job of jobs.filter((j: { state: string; steps: { effect: string }[] }) => j.state === "awaiting_approval" && j.steps.some((s) => /→ (139|141)\b/.test(s.effect))))
    await page.request.post(`/api/jobs/${job.id}/reject`, { headers, data: { reason: "" } });
});
