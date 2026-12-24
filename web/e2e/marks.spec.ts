import { expect, test, type Page } from "@playwright/test";
import { violations } from "./pages";

// The ground of the element system and of the look (docs/design-element-system.md,
// docs/design-look.md) on the test page of the demo. Real pages follow with their own tests.
const KINDS = ["important", "edited", "missing", "problem", "new", "done"] as const;
const SHAPES = ["box", "pill", "circle", "row"] as const;

declare const page: NonNullable<Window["page"]>; // in the browser

async function open(tab: Page) {
  await tab.goto("/#/demo/elements");
  await tab.locator("main.ed").waitFor();
  await tab.evaluate(() => page.ready());
}

const at = (tab: Page, id: string) => tab.locator(`[data-el="${id}"]`);
const quiet = (tab: Page) => tab.waitForFunction(() => !document.querySelector("[data-enter]"));

test("without the demo's address the app is the app; the page is there for tests", async ({ page: tab }) => {
  await tab.goto("/#/security"); // a real page: what it holds is its own
  await expect(tab.locator("main h1").first()).toBeVisible();
  const [root, ...others] = await tab.evaluate(async () => { await page.ready(); return page.index(); });
  expect(root).toEqual({ id: "page", parent: null, kind: "page", name: "OpsTend", marks: [], actions: [] });
  // Everything else belongs to the frame or to the page itself: it, or what it stands in,
  // is one of these or one of the page's own parts.
  const frame = ["brand", ...["operations", "systems", "applications", "jobs", "network", "security", "updates", "subscriptions", "cluster", "settings", "sheet", "my-keys", "my-subscriptions"].map((area) => `nav/${area}`), "theme", "search", "zorec"];
  const parents = new Map(others.map((entry) => [entry.id, entry.parent]));
  const top = (id: string): string => { const up = parents.get(id); return !up || up === "page" ? id : top(up); };
  expect(others.map((entry) => entry.id).filter((id) => !frame.includes(top(id)) && !top(id).startsWith("security/"))).toEqual([]);
  // None of the demo page's elements is here.
  await open(tab);
  const demo = await tab.evaluate((known) => page.index().map((entry) => entry.id).filter((id) => id !== "page" && !known.includes(id)), frame);
  expect(demo.length).toBeGreaterThan(0);
  expect(others.map((entry) => entry.id).filter((id) => demo.includes(id))).toEqual([]);
});

test("the index follows the page: parents, order, rows from data, what enters and leaves", async ({ page: tab }) => {
  await open(tab);
  const all = await tab.evaluate(() => page.index());
  const ids = all.map((e) => e.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(await tab.evaluate(() => page.twice())).toEqual([]);
  for (const [i, entry] of all.entries()) if (entry.parent) expect(ids.indexOf(entry.parent), entry.id).toBeLessThan(i);
  expect(all.every((e) => e.name)).toBe(true);
  expect(ids.slice(0, 4)).toEqual(["page", "shapes", "shapes/box", "shapes/pill"]);
  expect(all.find((e) => e.id === "guests")!.more).toBe(750);
  expect(JSON.stringify(all)).not.toContain("never-in-the-index");
  expect(await tab.evaluate(() => page.tree()!.children.find((c) => c.id === "marks")!.children.length)).toBe(24);

  await tab.evaluate(() => window.elementsDemo!.mount(20, "elements"));
  expect(await tab.evaluate(() => page.index({ under: "many" }).map((e) => e.id))).toEqual(["many", ...Array.from({ length: 20 }, (_, i) => `many/${i}`)]);
  await tab.evaluate(() => window.elementsDemo!.mount(0, "elements"));
  expect(await tab.evaluate(() => page.index({ under: "many" }).length)).toBe(1);
});

test("ready waits for the new address, so what follows it needs no wait", async ({ page: tab }) => {
  await tab.goto("/#/jobs");
  await tab.locator("main h1").waitFor();
  const [ids, result] = await tab.evaluate(async () => {
    location.hash = "/demo/elements";
    await page.ready();
    // The demo page is loaded on demand and asks for the session first; the app is still there until then.
    while (!page.find("actions")) await page.ready();
    return [page.index().length, await page.invoke("actions/words", "set", "typed")] as const;
  });
  expect(ids).toBeGreaterThan(50);
  expect(result).toEqual({ ok: true });
  await expect(at(tab, "actions/plain")).toHaveText("typed");
});

test("invoke: look and draft run, a change ends at its preview, a person's action is refused", async ({ page: tab }) => {
  await open(tab);
  const invoke = (id: string, action: string, input?: unknown) => tab.evaluate(([i, a, v]) => page.invoke(i as string, a as string, v), [id, action, input]);
  expect(await invoke("actions/words", "set", "new words")).toEqual({ ok: true });
  await expect(at(tab, "actions/plain")).toHaveText("new words");
  expect(await tab.evaluate(() => page.find("actions/words")!.value)).toBe("new words");
  expect(await invoke("actions/restart", "press")).toEqual({ ok: true, job: "job-1" });
  expect(await invoke("actions/restart", "at-once")).toMatchObject({ ok: false });
  expect(await invoke("actions/approve", "press")).toEqual({ ok: false, reason: "Only you can approve or reject this." });
  expect(await invoke("actions/off", "press")).toEqual({ ok: false, reason: "The machine is switched off." });
  expect(await invoke("actions/off", "fly")).toMatchObject({ ok: false });
  expect(await invoke("nowhere", "press")).toMatchObject({ ok: false });
});

for (const shape of SHAPES)
  test(`a mark on a ${shape} has its shape, lies behind it and is a little larger`, async ({ page: tab }) => {
    await open(tab);
    await at(tab, `shapes/${shape}`).scrollIntoViewIfNeeded();
    for (const kind of KINDS) {
      await tab.evaluate(([id, k]) => { page.clear("zorec"); page.mark(id, k as "new", "Look at this."); }, [`shapes/${shape}`, kind]);
      await expect(at(tab, `shapes/${shape}`).locator("> .mark-under[data-drawn] path").first()).toBeAttached();
      const seen = await at(tab, `shapes/${shape}`).evaluate((node) => {
        const under = node.firstElementChild!;
        const [a, b] = [node.getBoundingClientRect(), under.getBoundingClientRect()];
        // Points along the strokes, measured from the upper left corner of the underlay.
        const points = [...under.querySelectorAll<SVGPathElement>(".pen-line, .pen-stroke")].flatMap((path) =>
          Array.from({ length: 60 }, (_, i) => path.getPointAtLength((path.getTotalLength() * i) / 59)));
        return {
          mark: node.getAttribute("data-mark"), behind: getComputedStyle(under).zIndex, own: getComputedStyle(node).isolation,
          edges: [a.left - b.left, a.top - b.top, b.right - a.right, b.bottom - a.bottom],
          corner: Math.min(...points.map((p) => Math.hypot(p.x, p.y))),
          right: Math.max(...points.map((p) => p.x)) - b.width, bottom: Math.max(...points.map((p) => p.y)) - b.height,
          size: Math.min(b.width, b.height),
        };
      });
      expect(seen.mark).toBe(kind);
      expect([Number(seen.behind) < 0, seen.own]).toEqual([true, "isolate"]);
      for (const edge of seen.edges) { expect(edge, kind).toBeGreaterThanOrEqual(3); expect(edge, kind).toBeLessThanOrEqual(8); }
      expect(Math.abs(seen.right), `${kind}: the strokes reach the right edge`).toBeLessThan(6);
      expect(Math.abs(seen.bottom), `${kind}: and the lower one`).toBeLessThan(6);
      // A round shape leaves its corners free, a square one has a stroke there.
      if (shape === "pill" || shape === "circle") expect(seen.corner, kind).toBeGreaterThan(seen.size * 0.13);
      else expect(seen.corner, kind).toBeLessThan(6);
    }
  });

/** How many points of two pictures differ in brightness. In light the filling of "important"
 * is a pale tint: 20 of 256 steps, so 12 count as a difference. */
const differing = (tab: Page, pictures: string[]) => tab.evaluate(async (all) => {
  const grey = await Promise.all(all.map(async (data) => {
    const bitmap = await createImageBitmap(new Blob([Uint8Array.from(atob(data), (c) => c.charCodeAt(0))]));
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d")!;
    canvas.drawImage(bitmap, 0, 0);
    const { data: rgba } = canvas.getImageData(0, 0, bitmap.width, bitmap.height);
    return Array.from({ length: rgba.length / 4 }, (_, i) => 0.3 * rgba[4 * i] + 0.59 * rgba[4 * i + 1] + 0.11 * rgba[4 * i + 2]);
  }));
  return grey.flatMap((a, i) => grey.slice(i + 1).map((b, j) => ({ pair: [i, i + 1 + j], points: a.filter((v, k) => Math.abs(v - b[k]) > 12).length })));
}, pictures);

for (const scheme of ["light", "dark"] as const)
  for (const how of ["drawn", "outlined"] as const)
    test(`the six kinds differ without colour and without their badge (${scheme}, ${how})`, async ({ page: tab }) => {
      await tab.emulateMedia({ colorScheme: scheme });
      await open(tab);
      await tab.addStyleTag({ content: "[data-mark]::after { display: none !important; }" });
      const box = (await at(tab, "shapes/box").boundingBox())!;
      const clip = { x: box.x - 8, y: box.y - 8, width: box.width + 16, height: box.height + 16 };
      const pictures: string[] = [];
      for (const kind of KINDS) {
        await tab.evaluate(([k, css]) => {
          page.clear("zorec");
          // Fifty others first use up what the pen draws at once.
          if (css) { window.elementsDemo!.mount(50, "elements"); for (let i = 0; i < 50; i++) page.mark(`many/${i}`, "done"); }
          page.mark("shapes/box", k as "new");
        }, [kind, how === "outlined"] as const);
        if (how === "outlined") await expect(tab.locator(".mark-under[data-drawn]")).toHaveCount(50);
        else await expect(at(tab, "shapes/box").locator("> .mark-under[data-drawn]")).toBeAttached();
        await quiet(tab);
        expect(await at(tab, "shapes/box").locator("> .mark-under[data-drawn]").count()).toBe(how === "drawn" ? 1 : 0);
        pictures.push((await tab.screenshot({ clip, scale: "css" })).toString("base64"));
      }
      for (const { pair, points } of await differing(tab, pictures))
        expect(points, `${KINDS[pair[0]]} and ${KINDS[pair[1]]}`).toBeGreaterThan(40);
    });

test("a mark says its sentence, goes with its owner and survives what React writes", async ({ page: tab }) => {
  await open(tab);
  const plain = at(tab, "actions/plain");
  await tab.evaluate(() => { page.mark("actions/plain", "missing", "Please fill this in.", "form"); page.mark("actions/plain", "problem", "It is wrong."); });
  await expect(plain).toHaveAccessibleDescription("Problem: It is wrong. Missing: Please fill this in.");
  await expect(plain).toHaveAttribute("data-mark", "problem");
  await expect(tab.locator('.mark-words[role="status"]')).toHaveText("Plain words: It is wrong.");
  // React writes the words of this node as its only text and so throws the underlay out.
  await tab.evaluate(() => page.invoke("actions/words", "set", "other words"));
  await expect(plain).toHaveText("other words");
  await expect(plain.locator("> .mark-under")).toHaveCount(1);
  await tab.evaluate(() => page.clear("zorec"));
  await expect(plain).toHaveAttribute("data-mark", "missing");
  await expect(plain.locator("> .mark-under")).toHaveCount(1);
  await tab.evaluate(() => page.clear("form"));
  await expect(plain.locator("> .mark-under")).toHaveCount(0);
  expect(await plain.evaluate((n) => n.getAttributeNames().sort())).toEqual(["data-el", "data-kind", "data-shape"]);
  expect(await tab.evaluate(() => page.mark("page", "new") || page.mark("nowhere", "new"))).toBe(false);
});

test("leaving the page takes the marks of Zorec and the guide, not another part of the same address", async ({ page: tab }) => {
  await open(tab);
  await tab.evaluate(() => { page.mark("guests/500", "important"); page.mark("shapes/box", "new", "", "guide"); });
  const marked = () => tab.evaluate(() => page.index({ under: "guests", from: 400 }).filter((e) => e.marks.length).map((e) => e.id).concat(page.find("shapes/box")?.marks ?? []));
  expect(await marked()).toEqual(["guests/500", "new"]);
  await tab.evaluate(async () => { location.hash = "/demo/elements?tab=other"; await page.ready(); });
  expect(await marked()).toEqual(["guests/500", "new"]);
  await tab.evaluate(async () => { location.hash = "/jobs"; await page.ready(); location.hash = "/demo/elements"; });
  await tab.locator("main.ed").waitFor();
  expect(await marked()).toEqual([]);
});

for (const width of [1280, 390])
  test(`marks keep the page as wide as the screen and accessible (${width} px)`, async ({ page: tab }) => {
    await tab.setViewportSize({ width, height: 900 });
    await open(tab);
    await tab.evaluate(([kinds, shapes]) => {
      for (const k of kinds) for (const s of shapes) page.mark(`marks/${k}/${s}`, k, "Why it is marked.");
      page.mark("guests/101", "problem", "It does not answer.");
      page.mark("edge", "missing", "Needed.");
    }, [KINDS, SHAPES] as const);
    await at(tab, "edge").scrollIntoViewIfNeeded();
    await expect(at(tab, "edge")).toHaveAttribute("data-mark-edge", "");
    await expect(at(tab, "edge").locator("> .mark-under[data-drawn]")).toBeAttached();
    expect(await tab.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
    // The underlay of a table row spans the row.
    const [row, under] = await at(tab, "guests/101").evaluate((n) => [n, n.querySelector(".mark-under")!].map((e) => e.getBoundingClientRect().toJSON()));
    expect(Math.abs(under.width - row.width - 10)).toBeLessThan(6);
    expect(Math.abs(under.height - row.height - 10)).toBeLessThan(3);
    await quiet(tab);
    expect(await violations(tab)).toEqual([]);
  });

test("before the pen and beyond its budget a plain border of the same shape stands", async ({ page: tab }) => {
  await tab.setViewportSize({ width: 390, height: 844 });
  await open(tab);
  await tab.evaluate(() => scrollTo(0, 0));
  await expect(at(tab, "shapes/pill")).toHaveAttribute("data-drawn", "");
  const far = at(tab, "moves/ground"); // more than 300 px below the screen
  await expect(far).not.toHaveAttribute("data-drawn");
  const border = (id: string) => at(tab, id).evaluate((n) => [getComputedStyle(n).borderTopWidth, getComputedStyle(n).borderTopColor]);
  expect((await border("moves/ground"))[1]).toBe("rgb(23, 46, 50)");
  const size = await far.boundingBox();
  await far.scrollIntoViewIfNeeded();
  await expect(far).toHaveAttribute("data-drawn", "");
  expect((await border("moves/ground"))[1]).toBe("rgba(0, 0, 0, 0)");
  expect((await far.boundingBox())!.width, "nothing jumps").toBe(size!.width);
});

test("reduced motion: everything is there at once and nothing runs", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "reduce" });
  await open(tab);
  const running = await tab.evaluate(async () => {
    page.mark("shapes/box", "important");
    const counts = [];
    for (const what of ["page", "sheet", "note", "pose"]) {
      await page.invoke(`moves/${what}`, "come");
      await new Promise(requestAnimationFrame);
      await new Promise(requestAnimationFrame);
      counts.push(document.getAnimations().length + document.querySelectorAll("[data-enter]").length);
    }
    return counts;
  });
  expect(running).toEqual([0, 0, 0, 0]);
  await tab.evaluate(() => page.invoke("moves/sheet", "go"));
  await expect(tab.locator('[data-move="sheet"]')).toHaveCount(0);
});

test("with motion a part comes in and goes out with the shared times and changes no layout", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "no-preference" });
  await open(tab);
  for (const [what, ms] of [["page", 180], ["sheet", 240], ["pose", 180]] as const) {
    const [name, time, before, during] = await tab.evaluate(async (w) => {
      const box = document.querySelector<HTMLElement>(`[data-move="${w}"]`)!;
      const place = [box.offsetTop, box.offsetWidth, box.offsetHeight].join();
      // Read the moment the part starts to come in: it says so only for 600 ms, and on a busy
      // machine the two frames `invoke` waits for can take longer.
      const coming = new Promise<[string, unknown, string, string]>((read) => {
        const watch = new MutationObserver(() => {
          if (!box.dataset.enter) return;
          watch.disconnect();
          const [animation] = box.getAnimations() as CSSAnimation[];
          read([animation.animationName, animation.effect!.getTiming().duration, place, [box.offsetTop, box.offsetWidth, box.offsetHeight].join()]);
        });
        watch.observe(box, { attributes: true, attributeFilter: ["data-enter"] });
      });
      await page.invoke(`moves/${w}`, "come");
      return coming;
    }, what);
    expect([time, during], String(name)).toEqual([ms, before]);
  }
  // It goes out while it is still coming in: sent out the moment it starts to, however slow the machine.
  const gone = await tab.evaluate(async () => {
    const box = document.querySelector<HTMLElement>('[data-move="sheet"]')!;
    const sent = new Promise<{ left: string | undefined; start: number; going: Promise<unknown> }>((read) => {
      const watch = new MutationObserver(() => {
        if (!box.dataset.enter) return;
        watch.disconnect();
        const start = performance.now();
        const going = page.invoke("moves/sheet", "go");
        read({ left: box.dataset.leave, start, going });
      });
      watch.observe(box, { attributes: true, attributeFilter: ["data-enter"] });
    });
    await page.invoke("moves/sheet", "come");
    const { left, start, going } = await sent;
    await going;
    return [left, performance.now() - start >= 115];
  });
  expect(gone).toEqual(["sheet", true]);
  await expect(tab.locator('[data-move="sheet"]')).toHaveCount(0);
});

test("a page of more than 6,000 elements changes without a transition", async ({ page: tab }) => {
  await tab.emulateMedia({ reducedMotion: "no-preference" });
  await open(tab);
  // Whether the part said it comes in, noted when it says so: it takes that back after 600 ms.
  const comes = (what: string) => tab.evaluate(async (w) => {
    const box = document.querySelector<HTMLElement>(`[data-move="${w}"]`)!;
    let said: string | null = null;
    const watch = new MutationObserver(() => { said = box.dataset.enter ?? said; });
    watch.observe(box, { attributes: true, attributeFilter: ["data-enter"] });
    await page.invoke(`moves/${w}`, "come");
    await new Promise(requestAnimationFrame);
    await new Promise(requestAnimationFrame);
    watch.disconnect();
    return said;
  }, what);
  expect(await comes("page")).toBe("page");
  await quiet(tab);
  await tab.evaluate(() => window.elementsDemo!.mount(6000, "bare"));
  expect([await comes("page"), await comes("tab"), await comes("sheet")]).toEqual([null, null, "sheet"]);
});

test("nothing moves while the page is hidden", async ({ page: tab }) => {
  await open(tab);
  const paused = await tab.evaluate(() => {
    const see = (hidden: boolean) => {
      Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
      document.dispatchEvent(new Event("visibilitychange"));
      const box = document.createElement("i");
      document.body.append(box);
      const state = getComputedStyle(box).animationPlayState;
      box.remove();
      return state;
    };
    return [see(true), see(false)];
  });
  expect(paused).toEqual(["paused", "running"]);
});

test("on paper: white, no navigation, no Zorec", async ({ page: tab }) => {
  await tab.emulateMedia({ media: "print", colorScheme: "dark" });
  await tab.goto("/#/jobs");
  await expect(tab.locator("main h1").first()).toBeVisible();
  for (const part of [".nav", ".top", ".zorec-fab"]) await expect(tab.locator(part)).toBeHidden();
  expect(await tab.evaluate(() => [getComputedStyle(document.body).backgroundColor, getComputedStyle(document.body).color])).toEqual(["rgb(255, 255, 255)", "rgb(0, 0, 0)"]);
});

test("forced colours: no pen, the borders of the system, marks told apart by border and badge", async ({ page: tab, browserName }) => {
  test.skip(browserName === "webkit", "WebKit has no forced colours");
  await tab.emulateMedia({ forcedColors: "active" });
  await open(tab);
  await tab.evaluate((kinds) => { for (const k of kinds) page.mark(`marks/${k}/box`, k); }, KINDS);
  await expect(tab.locator(".pen")).toHaveCount(0);
  const seen = await tab.evaluate((kinds) => kinds.map((k) => {
    const node = document.querySelector(`[data-el="marks/${k}/box"]`)!;
    const under = getComputedStyle(node.querySelector(".mark-under")!);
    return { border: `${under.borderTopStyle} ${under.borderTopWidth}`, badge: getComputedStyle(node, "::after").content, own: getComputedStyle(node).borderTopWidth };
  }), KINDS);
  expect(new Set(seen.map((s) => s.badge)).size).toBe(6);
  expect(new Set(seen.map((s) => s.border)).size, "important and edited share the solid border").toBe(5);
  expect(seen.every((s) => s.own === "1px")).toBe(true);
});
