// Answers of GET /api/subscriptions and /mine in the contract's shape (docs/design-subscriptions.md),
// for the tests; the demo server has its own.
import type { Holder, Service, Subscriptions } from "../src/subscriptions/model";

const ago = (h: number) => new Date(Date.now() - h * 3600_000).toISOString();
const holder = (h: string, filled: Record<string, boolean>, over: Partial<Holder> = {}): Holder => ({
  holder: h, found_in: h === "household" ? "openbao-household" : "openbao-person", filled, changed_at: ago(20), mine: false, ...over,
});
const svc = (id: string, name: string, category: string, over: Partial<Service> = {}): Service => ({
  id, name, category, domains: [`${id}.com`], fields: ["username", "password"], own: false, holders: [], used_by: [], ...over,
});
const both = { username: true, password: true };

export const CATEGORIES = ["video", "anime", "music", "audiobooks-podcasts", "books-reading", "sport", "live-tv", "games", "accounts", "media-data", "other"];

/** As an administrator sees it: the household and every person. */
export const all = (): Subscriptions => ({
  categories: CATEGORIES,
  vault: { connected: false, last_sync: null },
  services: [
    svc("audible", "Audible", "audiobooks-podcasts", { holders: [holder("person:demo", both, { mine: true })] }),
    svc("crunchyroll", "Crunchyroll", "anime", { holders: [holder("household", { username: true, password: false })] }),
    svc("disney-plus", "Disney+", "video", { holders: [holder("person:anna", both)] }),
    svc("netflix", "Netflix", "video"),
    svc("radio-paradise", "Radio Paradise", "music", { own: true }),
    svc("spotify", "Spotify", "music", {
      holders: [holder("household", both), holder("person:anna", both)],
      used_by: [{ workload: "music-assistant", name: "Music Assistant", holder: "person:anna" }],
    }),
    svc("tmdb", "The Movie Database (TMDB)", "media-data", { domains: ["themoviedb.org"], fields: ["api_key"], holders: [holder("household", { api_key: true })] }),
  ],
});

/** As anyone else sees it: the household and themselves (common.md, 08:59). */
export const viewerView = (): Subscriptions => {
  const a = all();
  return { ...a, services: a.services.map((s) => ({ ...s, holders: s.holders.filter((h) => h.holder === "household" || h.mine) })) };
};

/** GET /api/subscriptions/mine for the demo's own person. */
export const mine = (person: string | null = "demo"): Subscriptions => {
  const a = all();
  return { ...a, person, services: a.services.map((s) => ({ ...s, holders: s.holders.filter((h) => h.mine), used_by: [] })) };
};
