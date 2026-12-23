// Honest labels (docs/design-element-system.md, section 4): what an element calls "look" or
// "draft" changes nothing, so nothing but GET and the calls that only read (group `reads` of
// changing-calls.json) may leave the browser when it is done; and what is for a person only is
// refused to Zorec on every page.
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { onlyReads } from "./changing-calls";
import { PAGES, settled } from "./pages";

declare const page: NonNullable<Window["page"]>; // in the browser

const reads: string[] = JSON.parse(readFileSync(new URL("./changing-calls.json", import.meta.url), "utf8")).groups.reads;

test.use({ serviceWorkers: "block" });
test.describe.configure({ timeout: 120_000 });

interface Offer { id: string; action: string; effect: string; person: boolean }

/** What the page offers right now, each once. Zorec's own window is not part of it. */
const offers = (tab: Page): Promise<Offer[]> => tab.evaluate(async () => {
  await page.ready().catch(() => undefined);
  return page.index().flatMap(({ id }) => {
    const spec = page.spec(id);
    if (!spec || !("actions" in spec) || spec.disabled || /^zorec(\/|$)/.test(id)) return [];
    return spec.actions.map((a) => ({ id, action: a.name, effect: a.effect, person: a.by === "person" }));
  });
});

/** Do it as Zorec would, with an input that fits. */
const invoke = (tab: Page, { id, action }: Offer) => tab.evaluate(async ([id, action]) => {
  const spec = page.spec(id);
  const input = spec && "actions" in spec ? spec.actions.find((a) => a.name === action)?.input : undefined;
  const value = input?.enum?.at(-1) ?? { boolean: spec?.value !== "true", number: 7, integer: 7, array: ["one"], string: "a text", object: {} }[input?.type ?? "string"];
  return page.invoke(id, action, value);
}, [id, action] as const);

const seen = new Set<string>();

for (const path of [...PAGES, "/demo/parts"])
  test(`${path}: looking and drafting send nothing, and Zorec does nothing that is for a person`, async ({ page: tab }) => {
    const sent: string[] = [];
    await tab.route("**/api/**", (route) => {
      const req = route.request();
      const call = `${req.method()} ${new URL(req.url()).pathname}`;
      if (onlyReads(call, reads)) return route.fallback();
      sent.push(call);
      return route.abort();
    });
    await tab.addInitScript(() => { window.open = () => null; });
    const home = async () => {
      await settled(tab, path);
      await tab.evaluate(() => page.ready()).catch(() => undefined);
    };
    await home();
    const done = new Set<string>();
    // What an action opens (a tab, a dialog) offers more; the frame is the same on every page.
    for (let more = true, turns = 0; more && turns < 150; turns++) {
      const next = (await offers(tab)).find((o) => !done.has(`${o.id} ${o.action}`) && !(seen.has(o.id) && /^(nav|theme|documentation|recovery)/.test(o.id)));
      more = next !== undefined;
      if (!next) break;
      done.add(`${next.id} ${next.action}`);
      seen.add(next.id);
      if (next.effect === "change" && !next.person) continue; // held in zorec-index.spec.ts and by the page groups
      const before = tab.url();
      const result = await invoke(tab, next);
      if (next.person) expect(result, `${next.id} is for a person`).toMatchObject({ ok: false, reason: expect.stringMatching(/^Only you can /) });
      expect(sent, `${next.effect} "${next.action}" of ${next.id} changed something`).toEqual([]);
      if (tab.url() !== before && !tab.url().startsWith(before.split("?")[0])) await home();
    }
  });
