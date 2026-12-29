// A machine's page says who holds its memory: the bar with its parts by name, what the kernel
// would end first today, and what it ended.
import { expect, test } from "@playwright/test";
import { contrast, sticksOut } from "./look-rules";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });

for (const width of [1280, 320]) {
  test(`the memory of a machine is told by name and size (${width} px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await settled(page, "/hosts/linux:nuc-a");
    const memory = page.locator('[data-el="host/memory"]');
    for (const part of ["Required services", "People's machines", "Not known to OpsTend", "Graphics memory (GTT)", "Not assigned", "Free"])
      await expect(memory.locator('[data-el="host/memory/parts"]')).toContainText(part);
    await expect(memory.locator('[data-el="host/memory/order/vm-104"]')).toContainText("mail-server");
    await expect(memory).toContainText("OpsTend does not know what these are: mail-server");
    await expect(memory).toContainText("OpsTend's order is not set here.");
    await expect(memory).toContainText("may take 24 GiB and are held 12 GiB at least");
    await expect(memory.locator('[data-el="host/memory/events"]')).toContainText("cc1plus");
    await expect(memory.locator('[data-el="host/memory/would"]')).toContainText("mail-server");
    await expect(memory.locator('[data-el="host/memory/would"]')).toContainText("Holds 25 % of the memory alone.");
    await expect(memory.locator('[data-el="host/memory/would"]')).toContainText("Holds 9 % of the memory, so it is left as it is.");
    await expect(memory.locator('[data-el="host/memory/order/service-cron.service"]')).toContainText("Basic services of the machine");
    await expect(memory.locator('[data-el="host/memory/found"]')).toContainText("ai.slice has a memory limit");
    expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
    expect(await contrast(page)).toEqual([]);
  });
}

test("setting the order is a job that shows what it changes first", async ({ page }) => {
  // nuc-a has a setup of its own: nothing to press there.
  await settled(page, "/hosts/linux:nuc-a");
  await expect(page.locator('[data-el="host/memory"]')).toContainText("OpsTend cannot take over what is already set up here yet.");
  const takeover = page.locator('[data-el="host/memory/takeover"]');
  await expect(takeover.locator('[data-el="host/memory/takeover/vm-104"]')).toContainText("-600 now");
  await expect(takeover).toContainText("Not running, so no value was measured");
  await expect(takeover).toContainText("would keep it as its own entry");
  // What is left out stays out of the job; the job says what is kept, and waits for a person.
  await page.locator('[data-el="host/memory/takeover/vm-104/keep"]').click();
  await page.locator('[data-el="host/memory/takeover/start"]').click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("/system.slice/ai.service 700, shell 200");
  await expect(dialog).toContainText("vm/100 -900");
  await expect(dialog).not.toContainText("vm/104");
  await expect(page.locator('[data-el="host/memory/order/on"]')).toHaveCount(0);
  await settled(page, "/hosts/linux:nuc-c");
  await page.locator('[data-el="host/memory/order/on"]').click();
  await expect(page.getByRole("dialog")).toContainText("required services last, throwaway work first");
});

test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("where the order is on, the early guard is offered as its own job", async ({ page }) => {
  await page.route("**/api/hosts/*/memory", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, found: { ...body.found, ours: true, can: true, early: false, can_early: true } } });
  });
  await settled(page, "/hosts/linux:nuc-c");
  await expect(page.locator('[data-el="host/memory"]')).toContainText("earlyoom would act when only about 6 GB are available.");
  await page.locator('[data-el="host/memory/early/on"]').click();
  await expect(page.getByRole("dialog")).toContainText("OpsTend installs the package when it is missing");
});

test("a start that found too little memory can be asked for all the same", async ({ page }) => {
  await settled(page, "/jobs");
  const jobs = await (await page.request.get("/api/jobs")).json();
  await page.route(`**/api/jobs/${jobs[0].id}`, async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    const step = { ...body.job.steps[0], action: "guest.power", params: { guest: "g", action: "start", fits: 4096 } };
    await route.fulfill({ response: answer, json: { ...body, job: { ...body.job, state: "failed", steps: [step] } } });
  });
  await settled(page, `/jobs/${jobs[0].id}`);
  await expect(page.getByTestId("start-anyway")).toContainText("It is a job of its own, for this one start.");
  await expect(page.locator('[data-el="start-anyway/prepare"]')).toBeEnabled();
});

test("the ceiling of the throwaway work is told and changed by a job", async ({ page }) => {
  await page.route("**/api/hosts/*/memory", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, ceiling_mb: 8192, found: { ...body.found, ours: true, can: true } } });
  });
  await settled(page, "/hosts/linux:nuc-c");
  const memory = page.locator('[data-el="host/memory"]');
  await expect(memory).toContainText("Builds, checks of images and trial copies get 8 GB together at most.");
  await memory.getByLabel("Ceiling for throwaway work (GB)").fill("6");
  await page.locator('[data-el="host/memory/ceiling/set"]').click();
  await expect(page.getByRole("dialog")).toContainText("use 6 GB of memory together at most");
  expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
});
