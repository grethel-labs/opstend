import { readFileSync } from "node:fs";
import { devices, expect, test, type Page } from "@playwright/test";
import { violations } from "./pages";

// The small model in the visitor's browser, offered by Zorec in the online demo for a
// question nothing was recorded for. A stand-in engine replaces wllama and the 400 MB
// download (window.opstendBrowserModel); one test runs the real download path against
// a refused file.

const catalog = (code: string): Record<string, string> =>
  JSON.parse(readFileSync(new URL(`../../src/opstend/locales/${code}.json`, import.meta.url), "utf8"));

/** The stand-in: download steps every `fakeDelay` ms, an answer in four pieces. */
async function standIn(page: Page, delay = 120) {
  await page.addInitScript((wait) => {
    const w = window as unknown as Record<string, unknown>;
    const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
    const stopped = () => Object.assign(new Error("stopped"), { code: "aborted" });
    w.fakeDelay = wait;
    w.prompts = [];
    w.opstendBrowserModel = {
      async stored() {
        return localStorage.getItem("fake-model") === "1";
      },
      async prepare(download: boolean, report: (step: unknown) => void, signal: AbortSignal) {
        if (localStorage.getItem("fake-model") !== "1" && !download) throw Object.assign(new Error("missing"), { code: "missing" });
        const total = 396705472;
        const stored = localStorage.getItem("fake-model") === "1";
        for (let i = 0; i <= (stored ? -1 : 10); i++) {
          if (signal.aborted) throw stopped();
          report({ phase: "download", done: (total * i) / 10, total });
          await sleep(w.fakeDelay as number);
        }
        report({ phase: "verify", done: total, total });
        await sleep(w.fakeDelay as number);
        report({ phase: "load" });
        await sleep(w.fakeDelay as number);
        if (signal.aborted) throw stopped();
        if (w.refuseKeep) return { kept: false, why: "Unexpected internal error." };
        localStorage.setItem("fake-model", "1");
        return undefined;
      },
      async generate(prompt: string, onText: (text: string) => void, signal: AbortSignal) {
        (w.prompts as string[]).push(prompt);
        for (const piece of ["Two ", "incidents ", "are ", "open."]) {
          if (signal.aborted) return;
          onText(piece);
          await sleep(40);
        }
      },
      async remove() {
        localStorage.removeItem("fake-model");
      },
    };
  }, delay);
}

async function ask(page: Page, question: string) {
  if (!(await page.locator("#zorec-q").count())) await page.locator(".zorec-fab").click();
  await page.locator("#zorec-q").fill(question);
  await page.locator("#zorec-q").press("Enter");
}

const prompts = (page: Page) => page.evaluate(() => (window as unknown as { prompts: string[] }).prompts);

test("a browser that does not keep the model still runs it, and says it will download it again", async ({ page }) => {
  await standIn(page, 20);
  await page.addInitScript(() => ((window as unknown as Record<string, unknown>).refuseKeep = true));
  await page.goto("./#/");
  await ask(page, "Is anything wrong with my backups?");
  // His own window: under "zorec/", so no part of the page he reads or presses.
  await expect(page.getByTestId("browser-model-offer").getByRole("button").first()).toHaveAttribute("data-el", /^zorec\//);
  await page.getByTestId("browser-model-offer").getByRole("button", { name: "Try Zorec with a small model in your browser" }).click();
  const answer = page.getByTestId("browser-model-answer");
  await expect(answer).toContainText("Two incidents are open.");
  await expect(page.getByTestId("browser-model-not-kept")).toHaveText(
    "This browser did not keep the model (Unexpected internal error.), so it runs from memory and is downloaded again next time. A private window often has too little room.",
  );
  await expect(answer.getByRole("button", { name: "Remove the model from this device" })).toHaveCount(0);
  expect(await violations(page)).toEqual([]);
});

test("an unrecorded question offers the model in the browser; its answer is marked and proposes nothing", async ({ page }) => {
  await standIn(page);
  await page.goto("./#/");
  await ask(page, "Is anything wrong with my backups?");
  const offer = page.getByTestId("browser-model-offer");
  await expect(offer).toBeVisible();
  await expect(page.locator(".zorec .msg").last()).toContainText("The online demo cannot do this");
  await expect(offer).toContainText("About 397 MB, downloaded once from Hugging Face. It runs on this device; nothing is sent anywhere.");
  expect(await violations(page)).toEqual([]);

  await offer.getByRole("button", { name: "Try Zorec with a small model in your browser" }).click();
  await expect(page.getByTestId("browser-model-progress")).toContainText(/Downloading the model: \d+ of 397 MB/);
  expect(await violations(page)).toEqual([]);

  const answer = page.getByTestId("browser-model-answer");
  await expect(answer).toContainText("Two incidents are open.");
  await expect(answer.locator(".meta")).toHaveText(/answered by Qwen3 0\.6B in your browser · [\d.]+ s/);
  // The demo cannot run jobs: a model answer never carries action buttons.
  await expect(page.locator(".zorec .msg").last().locator(".chips")).toHaveCount(0);
  expect(await violations(page)).toEqual([]);

  const [prompt] = await prompts(page);
  expect(prompt).toContain("Is anything wrong with my backups?\n\n(Answer in English.) /no_think");
  expect(prompt).toContain("Answer in English.");
  expect(prompt).toMatch(/<fleet_data>\nSummary:[\s\S]*Open incidents:[\s\S]*<\/fleet_data>/);

  // Once started in this tab, the next question goes to the model directly.
  await ask(page, "Which host is busiest?");
  await expect(answer).toHaveCount(2);
  await expect(answer.nth(1).locator(".meta")).toHaveText(/ s$/);
  expect(await prompts(page)).toHaveLength(2);

  await answer.nth(1).getByRole("button", { name: "Remove the model from this device" }).click();
  await expect(page.locator(".zorec")).toContainText("The model was removed from this device.");
  expect(await page.evaluate(() => localStorage.getItem("fake-model"))).toBeNull();
});

test("a stored model is offered without a download, and the download can be cancelled", async ({ page }) => {
  await standIn(page, 400);
  await page.goto("./#/");
  await ask(page, "What changed today?");
  const offer = page.getByTestId("browser-model-offer");
  await offer.getByRole("button", { name: "Try Zorec with a small model in your browser" }).click();
  await expect(page.getByTestId("browser-model-progress")).toBeVisible();
  await page.getByTestId("browser-model-progress").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByTestId("browser-model-progress")).toHaveCount(0);
  await expect(offer.getByRole("button", { name: "Try Zorec with a small model in your browser" })).toBeVisible();
  await expect(page.getByTestId("browser-model-answer")).toHaveCount(0);
  expect(await prompts(page)).toEqual([]);

  // As if it had been downloaded on an earlier visit.
  await page.evaluate(() => localStorage.setItem("fake-model", "1"));
  await page.reload();
  await page.evaluate(() => { (window as unknown as { fakeDelay: number }).fakeDelay = 20; });
  await ask(page, "What changed today?");
  const again = page.getByTestId("browser-model-offer").last();
  await expect(again).toContainText("is already on this device");
  await expect(again.getByRole("button", { name: "Remove the model from this device" })).toBeVisible();
  await again.getByRole("button", { name: "Answer with the model on this device" }).click();
  await expect(page.getByTestId("browser-model-answer")).toContainText("Two incidents are open.");
});

test("the model is told to answer in the language of the demo", async ({ page }) => {
  await standIn(page, 20);
  await page.goto("./#/");
  await page.evaluate(() => localStorage.setItem("opstend-demo-lang", "de"));
  await page.reload();
  const de = catalog("de");
  await page.getByRole("button", { name: de["Ask Zorec"] }).click();
  await ask(page, "Was ist los?");
  await page.getByRole("button", { name: de["Try Zorec with a small model in your browser"] }).click();
  await expect(page.getByTestId("browser-model-answer").locator(".meta")).toContainText(de["answered by {model} in your browser"].replace("{model}", "Qwen3 0.6B"));
  const [prompt] = await prompts(page);
  expect(prompt).toContain("Answer in German.");
  expect(prompt).toContain("Was ist los?\n\n(Answer in German.) /no_think");
});

test("a file of the wrong size is refused before anything is kept", async ({ page, context }) => {
  let served = 0;
  // The pinned URL, answered here: the real worker must refuse it.
  await context.route("https://huggingface.co/**", (route) => {
    served++;
    return route.fulfill({ status: 200, body: Buffer.alloc(1000), headers: { "content-type": "application/octet-stream", "access-control-allow-origin": "*" } });
  });
  await page.goto("./#/");
  await ask(page, "Is anything wrong with my backups?");
  await page.getByRole("button", { name: "Try Zorec with a small model in your browser" }).click();
  await expect(page.getByTestId("browser-model-offer").getByRole("alert")).toContainText("did not match the pinned size or SHA-256 checksum", { timeout: 20_000 });
  expect(served).toBe(1);
  expect(await page.evaluate(async () => (await (await caches.open("opstend-demo-model")).keys()).length)).toBe(0);
});

test.describe("on a phone", () => {
  const { defaultBrowserType: _engine, ...phone } = devices["Pixel 7"];
  test.use(phone);

  test("the offer fits, warns about memory and the answer shows", async ({ page }) => {
    await standIn(page, 20);
    await page.addInitScript(() => Object.defineProperty(Navigator.prototype, "deviceMemory", { get: () => 2 }));
    await page.goto("./#/");
    await ask(page, "Is anything wrong with my backups?");
    const offer = page.getByTestId("browser-model-offer");
    await expect(offer).toContainText("This device may not have enough memory");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
    expect(await violations(page)).toEqual([]);
    await offer.getByRole("button", { name: "Try Zorec with a small model in your browser" }).click();
    await expect(page.getByTestId("browser-model-answer")).toContainText("Two incidents are open.");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
  });
});
