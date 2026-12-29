// The page Subscriptions without React: the answer's shape (docs/design-subscriptions.md, "API"),
// initials of a tile, filtering and counting.

/** The password manager as a source, as `GET /api/subscriptions/vault` says it. */
export type VaultState = "pending" | "ok" | "setup" | "sign_in_failed" | "wrong_role" | "unreachable" | "unsupported";
export type FoundIn = "vault-person" | "vault-household" | "openbao-person" | "openbao-household" | "typed" | "nowhere" | "gone";
export type Holder = { holder: string; found_in: FoundIn; filled: Record<string, boolean>; changed_at: string; mine: boolean };
export type Use = { workload: string; name: string; holder: string };
export type Service = {
  id: string; name: string; category: string; domains: string[]; fields: string[]; own: boolean;
  holders: Holder[]; used_by: Use[];
};
export type Agreement = {
  id: string; application: string; name: string; service: string; service_name: string;
  state: "asked" | "agreed" | "declined"; by_name: string;
  answered_at?: string;
  can_take_back?: boolean; // agreed, and the question is on for the fleet
  removable?: boolean; // the application can do without the value
};
export type Subscriptions = {
  services: Service[]; categories: string[]; vault: { connected: boolean; last_sync: string | null; state?: VaultState };
  person?: string | null; blocked?: boolean; // only in /mine: the Directory person, empty for an account outside the Directory
  agreements?: Agreement[]; // only in /mine: what waits for your answer, and what you agreed to
};

/** Fields a person types without hiding them; all others are secrets. */
export const PLAIN_FIELDS = new Set(["username", "profile", "client_id"]);

/** Two characters for a tile: the first letters of the first two words ("Apple TV+" → "AT"),
 * a word's first letter and a trailing "+" ("Disney+" → "D+"), else the first two letters
 * ("Netflix" → "Ne"). Brand logos are never shipped. */
export function initials(name: string): string {
  const words = name.replace(/\(.*?\)/g, "").split(/[\s\-_/.]+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
  if (words.length === 0) return "?";
  if (words.length > 1) return (first(words[0]) + first(words[1])).toUpperCase();
  const w = words[0];
  if (w.endsWith("+") && w.length > 1) return `${first(w).toUpperCase()}+`;
  const letters = [...w].filter((c) => /[\p{L}\p{N}]/u.test(c));
  return letters[0].toUpperCase() + (letters[1] ?? "").toLowerCase();
}
const first = (word: string) => [...word].find((c) => /[\p{L}\p{N}]/u.test(c)) ?? "";

/** Whether a holder's entry has every field of the service filled. */
export const complete = (s: Service, h: Holder) => s.fields.every((f) => h.filled[f]);
export const isSet = (s: Service) => s.holders.length > 0;

export type Filter = { category: string; q: string; setOnly: boolean };

/** Services matching the search (name, id or a domain) and the chosen category; set ones first,
 * then the fleet's own. */
export function filterServices(list: Service[], f: Filter): Service[] {
  const q = f.q.trim().toLowerCase();
  const hit = (s: Service) => !q || s.name.toLowerCase().includes(q) || s.id.includes(q) || s.domains.some((d) => d.includes(q));
  const shown = list.filter((s) => hit(s) && (f.category === "all" || s.category === f.category) && (!f.setOnly || isSet(s)));
  // Of those without an entry the fleet's own come first: a service just added is seen.
  const unset = shown.filter((s) => !isSet(s));
  return [...shown.filter(isSet), ...unset.filter((s) => s.own), ...unset.filter((s) => !s.own)];
}

/** How many services each chip stands for, under the current search. */
export function counts(list: Service[], q: string, categories: string[]): { all: number; set: number; by: Record<string, number> } {
  const found = filterServices(list, { category: "all", q, setOnly: false });
  return {
    all: found.length,
    set: found.filter(isSet).length,
    by: Object.fromEntries(categories.map((c) => [c, found.filter((s) => s.category === c).length])),
  };
}

/** The id of a new service from its name: lower case, dashes, as the server checks it. */
export function slug(name: string): string {
  return name.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/\+/g, "-plus").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48);
}

/** "person:anna" → "anna"; the household stays "household". */
export const personOf = (holder: string) => (holder.startsWith("person:") ? holder.slice(7) : null);
