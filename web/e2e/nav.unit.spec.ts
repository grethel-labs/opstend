import { expect, test } from "@playwright/test";
import { areas, currentArea, ownAreas, room, split } from "../src/look/nav";

const t = (text: string) => text;
const ids = (list: { id: string }[]) => list.map((area) => area.id);
const ORDER = ["operations", "systems", "applications", "jobs", "network", "security", "updates", "subscriptions", "cluster", "settings"];

test("the room decides on the navigation: full from 1100 px, narrow from 700, a bar below", () => {
  for (const [width, kind] of [[1920, "full"], [1100, "full"], [1099, "narrow"], [700, "narrow"], [699, "bar"], [320, "bar"]] as const)
    expect(room(width, 900).kind, `${width} px`).toBe(kind);
});

test("a narrow rail holds a row for every 66 px and its gap, 54 px in a low window; a bar one place for every 76 px", () => {
  expect(room(820, 1180)).toEqual({ kind: "narrow", row: 66, places: 15 });
  expect(room(820, 600)).toEqual({ kind: "narrow", row: 66, places: 7 });
  expect(room(844, 599)).toEqual({ kind: "narrow", row: 54, places: 9 });
  expect(room(844, 390)).toEqual({ kind: "narrow", row: 54, places: 5 });
  expect(room(390, 844)).toEqual({ kind: "bar", places: 5 });
  expect(room(699, 844)).toEqual({ kind: "bar", places: 9 });
});

test("areas come out of More in their order, and the last place is kept for More", () => {
  const all = areas(t, true);
  expect(ids(split(all, room(390, 844)).shown)).toEqual(ORDER.slice(0, 4));
  expect(ids(split(all, room(820, 600)).shown)).toEqual(ORDER.slice(0, 6));
  expect(ids(split(all, room(820, 1180)).shown)).toEqual(ORDER);
  // Never fewer than three, however small the window is.
  expect(ids(split(all, room(200, 844)).shown)).toEqual(ORDER.slice(0, 3));
  expect(ids(split(all, room(800, 150)).shown)).toEqual(ORDER.slice(0, 3));
  // The full rail shows all of them and has no More.
  expect(split(all, room(1440, 900))).toEqual({ shown: all, more: [] });
});

test("every area is in the navigation or in More, once, at every size", () => {
  for (const admin of [true, false])
    for (let width = 200; width < 1300; width += 45)
      for (let height = 150; height < 1300; height += 90) {
        const all = areas(t, admin);
        const { shown, more } = split(all, room(width, height));
        expect(ids([...shown, ...more]).sort(), `${width} × ${height}`).toEqual(ids(all).sort());
      }
});

test("what is only the person's own waits in More, also when everything else fits", () => {
  expect(ids(split(areas(t, true), room(820, 1180)).more)).toEqual(["my-keys", "sheet", "my-subscriptions"]);
  // Who has nothing but that sees it at once, and needs no More.
  expect(split(ownAreas(t), room(390, 844))).toEqual({ shown: ownAreas(t), more: [] });
});

test("only an administrator has the subscriptions of the household", () => {
  expect(ids(areas(t, false))).toEqual(ids(areas(t, true)).filter((id) => id !== "subscriptions"));
});

test("a page belongs to one area, also a page below it", () => {
  const at = (path: string) => currentArea(areas(t, true), path)?.id;
  expect(at("/")).toBe("operations");
  expect(at("/infra/add")).toBe("systems");
  for (const path of ["/hosts/a", "/guests/b", "/devices/c"]) expect(at(path)).toBe("systems");
  expect(at("/apps/install/whoami")).toBe("applications");
  expect(at("/network/vlans")).toBe("network");
  expect(at("/subscriptions")).toBe("subscriptions");
  expect(at("/subscriptions/mine")).toBe("my-subscriptions");
  expect(at("/console")).toBeUndefined();
  expect(at("/networks")).toBeUndefined();
});
