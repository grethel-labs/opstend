// Unit tests of the page Subscriptions: initials of the tiles, search, chips, ids of new services.
import { expect, test } from "@playwright/test";
import { complete, counts, filterServices, initials, slug, type Service } from "../src/subscriptions/model";

const svc = (id: string, name: string, over: Partial<Service> = {}): Service => ({
  id, name, category: "video", domains: [`${id}.com`], fields: ["username", "password"], own: false, holders: [], used_by: [], ...over,
});
const held = { holder: "household", found_in: "openbao-household" as const, filled: { username: true, password: true }, changed_at: "", mine: false };

test("tiles get initials, never a logo", () => {
  expect(initials("Netflix")).toBe("Ne");
  expect(initials("Disney+")).toBe("D+");
  expect(initials("Apple TV+")).toBe("AT");
  expect(initials("Max (HBO)")).toBe("Ma");
  expect(initials("The Movie Database (TMDB)")).toBe("TM");
  expect(initials("1&1 TV")).toBe("1T");
  expect(initials("3sat")).toBe("3s");
  expect(initials("")).toBe("?");
});

test("search finds by name, id and domain; set services come first", () => {
  const list = [svc("netflix", "Netflix"), svc("spotify", "Spotify", { category: "music", holders: [held] }), svc("tmdb", "TMDB", { category: "media-data", domains: ["themoviedb.org"] })];
  expect(filterServices(list, { category: "all", q: "", setOnly: false }).map((s) => s.id)).toEqual(["spotify", "netflix", "tmdb"]);
  expect(filterServices(list, { category: "all", q: "moviedb", setOnly: false }).map((s) => s.id)).toEqual(["tmdb"]);
  expect(filterServices(list, { category: "music", q: "", setOnly: false }).map((s) => s.id)).toEqual(["spotify"]);
  expect(filterServices(list, { category: "all", q: "", setOnly: true }).map((s) => s.id)).toEqual(["spotify"]);
  expect(counts(list, "", ["video", "music", "media-data", "other"])).toEqual({ all: 3, set: 1, by: { video: 1, music: 1, "media-data": 1, other: 0 } });
  expect(counts(list, "spot", ["video", "music"]).by).toEqual({ video: 0, music: 1 });
});

test("a service the fleet added comes first among those without an entry", () => {
  const list = [svc("netflix", "Netflix"), svc("tmdb", "TMDB"), svc("mine", "Mine", { own: true }), svc("set", "Set", { holders: [held] })];
  expect(filterServices(list, { category: "all", q: "", setOnly: false }).map((s) => s.id)).toEqual(["set", "mine", "netflix", "tmdb"]);
});

test("an entry is complete only with every field filled", () => {
  const s = svc("os", "OpenSubtitles", { fields: ["username", "password", "api_key"] });
  expect(complete(s, held)).toBe(false);
  expect(complete(s, { ...held, filled: { username: true, password: true, api_key: true } })).toBe(true);
});

test("a new service's id is made from its name as the server wants it", () => {
  expect(slug("Radio Paradise")).toBe("radio-paradise");
  expect(slug("Disney+")).toBe("disney-plus");
  expect(slug("\u00d61 \u00d6-Klassik")).toBe("o1-o-klassik");
});
