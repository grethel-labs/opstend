import { expect, test } from "@playwright/test";
import { Register, ROWS } from "../src/elements/register";
import type { AnySpec, ControlSpec, ListSpec } from "../src/elements/types";

const part = (id: string, kind: AnySpec["kind"] = "text", more: Partial<AnySpec> = {}) => ({ id, kind, name: `Name of ${id}`, ...more }) as AnySpec;
const button = (id: string, name = "press"): ControlSpec => ({ ...part(id), kind: "button", actions: [{ name, effect: "look", run: async () => ({ ok: true }) }] });
const ids = (register: Register<number>, branch = {}) => register.index(branch).map((e) => e.id);
const inOrder = () => new Register<number>((a, b) => a < b);

test("parents come before children, siblings as they stand on the page, not as they entered", () => {
  const r = inOrder();
  r.add(part("config/b"), "config", 5); // React enters children before their parent
  r.add(part("config/a"), "config", 3);
  r.add(part("config", "section"), "page", 2);
  r.add(part("page", "page"), null, 0);
  r.add(part("head"), "page", 1);
  expect(ids(r)).toEqual(["page", "head", "config", "config/a", "config/b"]);
  r.add(part("config/ab"), "config", 4);
  r.add(part("config/c"), "config", 9);
  expect(ids(r, { under: "config" })).toEqual(["config", "config/a", "config/ab", "config/b", "config/c"]);
});

test("an element leaves the index, also when others came and went meanwhile", () => {
  const r = inOrder();
  r.add(part("page", "page"), null, 0);
  const leave = [1, 2, 3, 4].map((i) => r.add(part(`x${i}`), "page", i));
  expect(ids(r)).toHaveLength(5);
  leave[1]();
  r.add(part("x2b"), "page", 2);
  leave[3]();
  expect(ids(r)).toEqual(["page", "x1", "x2b", "x3"]);
  expect(r.find("x2")).toBeUndefined();
  leave[1](); // leaving twice does nothing
  expect(r.size).toBe(4);
});

test("an element without its parent still belongs to the page", () => {
  const r = inOrder();
  r.add(part("page", "page"), null, 0);
  const leave = r.add(part("box", "section"), "page", 1);
  r.add(part("box/in"), "box", 2);
  leave();
  expect(ids(r)).toEqual(["page", "box/in"]);
  expect(r.tree()!.children.map((c) => c.id)).toEqual(["box/in"]);
});

test("a change is in the index; the same said again changes nothing", () => {
  const r = inOrder();
  r.add(part("page", "page"), null, 0);
  r.add(button("save"), "page", 1);
  const first = r.index();
  expect(r.index(), "kept until something changes").toBe(first);
  r.update(1, button("save")); // new functions, the same words
  expect(r.index()).toBe(first);
  r.update(1, { ...button("save"), state: "busy", name: "Saving" } as AnySpec);
  expect(r.index()[1]).toMatchObject({ name: "Saving", state: "busy", actions: [{ name: "press", effect: "look" }] });
  expect(first[1].name, "an index given out before stays as it was").toBe("Name of save");
});

test("the newest functions of an action are kept even when the index stays the same", async () => {
  const r = inOrder();
  r.add(button("save"), null, 1);
  const newer = button("save");
  newer.actions[0].run = async () => ({ ok: true, job: "newer" });
  r.update(1, newer);
  expect(await (r.spec("save") as ControlSpec).actions[0].run()).toEqual({ ok: true, job: "newer" });
});

test("two elements with one id: the first counts, the id is reported, the second follows", () => {
  const r = inOrder();
  const leave = r.add(part("a", "text", { value: "first" }), null, 1);
  const leaveSecond = r.add(part("a", "text", { value: "second" }), null, 2);
  expect(r.twice).toEqual(["a"]);
  expect(r.find("a")!.value).toBe("first");
  r.update(2, part("a", "text", { value: "second, newer" }));
  expect(r.find("a")!.value).toBe("first");
  leave();
  expect(r.twice).toEqual([]);
  expect(r.find("a")!.value).toBe("second, newer");
  leaveSecond();
  expect(r.size).toBe(0);
});

test("the value of a secret or a password never enters", () => {
  const r = inOrder();
  const secret = { ...part("token", "secret", { value: "hunter2", share: "value" }), actions: [] } as AnySpec;
  r.add(secret, null, 1);
  r.update(1, { ...secret, value: "hunter3", name: "Token" } as AnySpec);
  r.add({ ...part("list", "list"), rows: { count: 1, at: () => part("list/p", "password", { value: "hunter4" }) } } as ListSpec, null, 2);
  expect(JSON.stringify([r.index(), r.tree(), r.find("token"), r.spec("token"), r.find("list/p"), r.spec("list/p")])).not.toContain("hunter");
});

test("a long list gives 50 rows from its data and says how many are left", () => {
  const r = inOrder();
  let asked = 0;
  const rows = { count: 800, at: (i: number) => (asked++, part(`guests/${i}`, "row")) };
  r.add(part("page", "page"), null, 0);
  r.add({ ...part("guests", "list"), rows } as ListSpec, "page", 1);
  r.add(button("guests/new"), "guests", 2);
  // Two rows are drawn, one of them far down; a drawn row brings what is in it.
  r.add(part("guests/1", "row", { value: "drawn" }), "guests", 3);
  r.add(button("guests/1/start"), "guests/1", 4);
  r.add(part("guests/700", "row"), "guests", 5);
  const all = r.index();
  expect(asked, "only the rows someone sees are read").toBeLessThanOrEqual(3 * ROWS);
  expect(all.find((e) => e.id === "guests")!.more).toBe(750);
  expect(all.filter((e) => e.kind === "row")).toHaveLength(50);
  expect(all.slice(2, 6).map((e) => e.id)).toEqual(["guests/0", "guests/1", "guests/1/start", "guests/2"]);
  expect(all.find((e) => e.id === "guests/1")!.value).toBe("drawn");
  expect(all.at(-1)!.id).toBe("guests/new");
  const next = r.index({ under: "guests", from: 750 });
  expect(next[0]).not.toHaveProperty("more");
  expect(next.slice(1).map((e) => e.id)).toEqual(Array.from({ length: 50 }, (_, i) => `guests/${750 + i}`));
  expect(r.find("guests/799")).toMatchObject({ parent: "guests", kind: "row" });
  expect(r.find("guests/800")).toBeUndefined();
});

test("a list without data is cut the same way", () => {
  const r = inOrder();
  r.add(part("l", "list"), null, 0);
  for (let i = 0; i < 60; i++) r.add(part(`l/${i}`, "row"), "l", i + 1);
  expect(r.index()[0].more).toBe(10);
  expect(ids(r, { under: "l", from: 50 })).toHaveLength(11);
});

test("the tree holds the same entries; depth cuts it", () => {
  const r = inOrder();
  r.add(part("page", "page"), null, 0);
  r.add(part("a", "section"), "page", 1);
  r.add(part("a/b", "section"), "a", 2);
  r.add(part("a/b/c"), "a/b", 3);
  expect(r.tree()!.children[0].children[0].children[0].id).toBe("a/b/c");
  expect(r.tree(), "kept").toBe(r.tree());
  const cut = r.tree({ under: "a", depth: 1 })!;
  expect([cut.id, cut.children[0].id, cut.children[0].children]).toEqual(["a", "a/b", []]);
  expect(r.tree({ under: "nothing" })).toBeNull();
});

test("marks: strongest first, one owner clears only its own, they outlive the element", () => {
  const r = inOrder();
  const leave = r.add(part("a"), null, 1);
  r.mark("a", { kind: "edited", owner: "form" });
  r.mark("a", { kind: "important", owner: "zorec", why: "Look here" });
  r.mark("a", { kind: "important", owner: "zorec", why: "Look again" });
  expect(r.index()[0].marks).toEqual(["important", "edited"]);
  expect(r.marksOn("a")[0].why).toBe("Look again");
  leave();
  r.add(part("a"), null, 1);
  expect(r.clear("zorec")).toEqual(["a"]);
  expect(r.index()[0].marks).toEqual(["edited"]);
  expect(r.clear("zorec")).toEqual([]);
  expect(r.clear("form", "a", "missing")).toEqual([]);
  expect(r.clear("form", "a", "edited")).toEqual(["a"]);
});

test("the time grows no faster than the count: 5,000 and 50,000 entries", () => {
  // The shortest of several runs: a pause of the machine lengthens one, not all.
  const shortest = (runs: number, work: () => void) => {
    let best = Infinity;
    for (let i = 0; i < runs; i++) {
      const start = performance.now();
      work();
      best = Math.min(best, performance.now() - start);
    }
    return best;
  };
  const measure = (count: number) => {
    let r = inOrder();
    const fill = shortest(5, () => {
      r = inOrder();
      r.add(part("page", "page"), null, 0);
      for (let i = 0; i < count; i++) r.add(part(`s${i % 100}/${i}`), `s${i % 100}`, i);
      for (let i = 0; i < 100; i++) r.add(part(`s${i}`, "section"), "page", i);
      expect(r.index()).toHaveLength(count + 101);
    });
    let turn = 0;
    const change = shortest(10, () => {
      r.update(7, part("s7/7", "text", { value: String(turn++) }));
      r.index();
    });
    return { fill, change };
  };
  const [small, large] = [measure(5_000), measure(50_000)];
  console.log(`5,000: ${JSON.stringify(small)}; 50,000: ${JSON.stringify(large)} ms`);
  // Ten times as many entries; sorting adds a little, and the caches of the processor more.
  expect(large.fill).toBeLessThan(small.fill * 40);
  expect(large.change).toBeLessThan(small.change * 40);
});
