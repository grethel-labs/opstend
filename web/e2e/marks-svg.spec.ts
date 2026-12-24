import { expect, test, type Page } from "@playwright/test";

// A mark on a node inside an SVG (#784, docs/design-element-system.md, section 4): a second copy
// of the node's outline behind it, and the badge. Tried on a small drawing put into the test page.
declare const page: NonNullable<Window["page"]>; // in the browser

const DRAWING = `<svg id="drawing" viewBox="0 0 300 100" width="300" height="100" style="display:block;overflow:visible">
  <g data-el="draw/group" data-kind="fact" data-shape="box"><rect x="20" y="30" width="80" height="40" fill="white" stroke="black"/><text x="30" y="55">one</text></g>
  <rect data-el="draw/shape" x="130" y="30" width="40" height="40" transform="translate(5 0)" fill="white" stroke="black"/>
  <g id="a"><g class="base"><circle cx="220" cy="50" r="20" fill="white" stroke="black"/></g></g>
  <g id="b"><g class="base"><rect x="250" y="40" width="20" height="20" fill="white" stroke="black"/></g></g>
  <g data-el="draw/parts" data-outline=".base"></g>
</svg>`;

async function open(tab: Page) {
  await tab.goto("/#/demo/elements");
  await tab.locator("main.ed").waitFor();
  await tab.evaluate(async (svg) => {
    await page.ready();
    document.querySelector("main")!.insertAdjacentHTML("afterbegin", svg);
    const { register } = page as unknown as { register: { add: (spec: unknown, parent: null, node: Element) => void } };
    for (const node of document.querySelectorAll("#drawing [data-el]")) register.add({ id: node.getAttribute("data-el"), kind: "fact", name: node.getAttribute("data-el") }, null, node);
  }, DRAWING);
}

const seen = (tab: Page) => tab.evaluate(() => {
  const svg = document.querySelector("#drawing")!;
  return [...svg.querySelectorAll(".mark-svg, .mark-badge")].map((part) => ({
    of: part.parentElement === svg ? "beside" : part.parentElement!.getAttribute("data-el"),
    class: part.getAttribute("class"),
    first: part === part.parentElement!.firstElementChild,
    words: part.querySelectorAll("text").length,
    named: part.querySelectorAll("[data-el], [id]").length,
    stroke: getComputedStyle(part.querySelector("rect, circle")!).stroke,
  }));
});

for (const kind of ["important", "missing", "problem"] as const)
  test(`a group in a drawing gets its outline behind it and the badge (${kind})`, async ({ page: tab }) => {
    await open(tab);
    await tab.evaluate((k) => page.mark("draw/group", k, "Why."), kind);
    await expect.poll(async () => (await seen(tab)).length).toBe(2);
    const [copy, badge] = await seen(tab);
    expect(copy).toMatchObject({ of: "draw/group", class: `mark-svg mark-${kind}`, first: true, words: 0, named: 0 });
    expect(copy.stroke).not.toBe("none");
    expect(badge).toMatchObject({ of: "draw/group", class: `mark-badge mark-${kind}` });
    // The sign is there and stands at the upper right corner of the node.
    await expect(tab.locator("#drawing .mark-badge text")).toHaveText({ important: "→", missing: "?", problem: "!" }[kind]);
    await expect(tab.locator("#drawing .mark-badge")).toHaveAttribute("transform", "translate(100, 30)");
    expect(await tab.locator("#drawing .mark-svg > g").count()).toBe(kind === "problem" ? 3 : 1);
  });

test("a single shape has them beside it, and they go with the mark", async ({ page: tab }) => {
  await open(tab);
  await tab.evaluate(() => page.mark("draw/shape", "new"));
  await expect.poll(async () => (await seen(tab)).length).toBe(2);
  const [copy, badge] = await seen(tab);
  expect([copy.of, badge.of]).toEqual(["beside", "beside"]);
  expect(copy.stroke).not.toBe("none");
  await expect(tab.locator("#drawing .mark-badge")).toHaveAttribute("transform", "translate(5 0) translate(170, 30)");
  expect(await tab.evaluate(() => document.querySelector(".mark-svg")!.nextElementSibling!.getAttribute("data-el"))).toBe("draw/shape");
  await tab.evaluate(() => page.clear("zorec"));
  await expect(tab.locator("#drawing :is(.mark-svg, .mark-badge)")).toHaveCount(0);
  await expect(tab.locator('#drawing [data-el="draw/shape"]')).not.toHaveAttribute("data-mark");
});

test("a node of several parts takes the parts it names; a new kind replaces the old one", async ({ page: tab }) => {
  await open(tab);
  await tab.evaluate(() => page.mark("draw/parts", "done"));
  await expect(tab.locator("#drawing .mark-svg :is(circle, rect)")).toHaveCount(2);
  await tab.evaluate(() => page.mark("draw/parts", "problem"));
  await expect(tab.locator("#drawing .mark-svg")).toHaveCount(1);
  await expect(tab.locator("#drawing .mark-svg")).toHaveAttribute("class", "mark-svg mark-problem");
  await expect(tab.locator("#drawing .mark-badge")).toHaveCount(1);
});
