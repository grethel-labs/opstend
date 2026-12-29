import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { api, UNCHANGED, onLive, type Session } from "./api";
import { catalog } from "./demo/online";
import { ONLINE_DEMO } from "./mode";
import { Reloader } from "./reload";
import { shownHash } from "./elements/leave";

// --- language -------------------------------------------------------------------
// One catalog per language lives on the server (src/opstend/locales/<lang>.json) and is
// shared by the API and the web app. English is the source text and the fallback.

export type Lang = string;
export type Catalog = Record<string, string>;
export const LangContext = createContext<{ lang: Lang; catalog: Catalog }>({ lang: "en", catalog: {} });

export function format(template: string, params?: Record<string, unknown>) {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (m, key: string) => (key in params ? String(params[key]) : m));
}

/** t("Restart {service}", { service }) – English source text, translated from the catalog. */
export function useT() {
  const { catalog } = useContext(LangContext);
  return useCallback(
    (template: string, params?: Record<string, unknown>) => format(catalog[template] ?? template, params),
    [catalog],
  );
}

/** The form of a text for one thing or for any other number, by the language's plural
 * rule, called as tn(one, other, count). Both forms are English source texts,
 * each translated on its own; the parameters are `{ count }` unless given. */
export function useTn() {
  const { lang, catalog } = useContext(LangContext);
  return useCallback(
    (one: string, other: string, count: number, params?: Record<string, unknown>) => {
      const form = isOne(lang, count) ? one : other;
      return format(catalog[form] ?? form, params ?? { count });
    },
    [lang, catalog],
  );
}

/** Whether `count` takes the form for one thing in `lang` (in French 0 and 1, in English
 * and German only 1); the same rule as the server's (`opstend.i18n.is_one`). */
export function isOne(lang: Lang, count: number) {
  try {
    return new Intl.PluralRules(lang).select(count) === "one";
  } catch {
    return count === 1;
  }
}

export function useLang() {
  return useContext(LangContext).lang;
}

export async function loadCatalog(lang: Lang): Promise<Catalog> {
  if (lang === "en") return {};
  if (ONLINE_DEMO) return catalog();
  try {
    const res = await fetch(`/api/i18n/${encodeURIComponent(lang)}`, { cache: "no-store" });
    return res.ok ? await res.json() : {};
  } catch {
    return {};
  }
}

// --- session --------------------------------------------------------------------

export const SessionContext = createContext<{ session: Session; refresh: () => void } | null>(null);

export function useSession() {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("no session");
  return ctx;
}

export function useCan(role: "viewer" | "operator" | "admin") {
  const { session } = useSession();
  const rank = { ai: -1, viewer: 0, operator: 1, admin: 2 };
  return rank[session.role ?? "viewer"] >= rank[role];
}

// --- cut off from the cluster ------------------------------------------------------
// A node that hears no leader acts only for its own machine (island mode). Pages read
// this to disable what needs the cluster and to say why.

export type Island = { since: string | null; state_from: string | null };
export const IslandContext = createContext<Island | null>(null);

/** The overview the navigation counts from, for the start page: one request, not two. */
export const OverviewContext = createContext<unknown>(null);

/** The reason why something that needs the cluster cannot be done now, or null. */
export function useIsland() {
  const island = useContext(IslandContext);
  const t = useT();
  return island ? t("This machine is cut off from the cluster, and this needs the cluster. OpsTend acts only for this machine, within your automation rules.") : null;
}

// --- routing --------------------------------------------------------------------

function readHash() {
  const raw = window.location.hash.replace(/^#/, "") || "/";
  const [path, query = ""] = raw.split("?");
  return { path: path || "/", params: new URLSearchParams(query) };
}

let moves = 0;
window.addEventListener("hashchange", () => { moves++; });

/** Call it now, ask the result later: has the person left this page meanwhile? The count
 *  tells also when they came back to the same address. The address tells at once; the
 *  event that is counted comes a moment after it has changed. */
export function watchLeaving() {
  const count = moves;
  const address = window.location.hash;
  return () => moves !== count || window.location.hash !== address;
}

function subscribe(cb: () => void) {
  window.addEventListener("hashchange", cb);
  return () => window.removeEventListener("hashchange", cb);
}

export function useRoute() {
  const hash = useSyncExternalStore(subscribe, shownHash, () => "");
  return useMemo(() => readHash(), [hash]);
}

export function go(path: string) {
  window.location.hash = path;
}

export function href(path: string) {
  return `#${path}`;
}

// --- data -----------------------------------------------------------------------

/** Load JSON from the API and load it again on live events: at most once a second,
 * never twice at once (see `Reloader`). `reload()`, after a person's own action, loads
 * at once; `refresh()`, for a timer, keeps to the same limit as live events. */
export function useData<T>(path: string | null, live: string[] = ["job", "tick", "incidents", "event"]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reloader = useRef<Reloader | null>(null);

  useEffect(() => {
    if (!path) return;
    let alive = true;
    // The tag of the answer shown. That of an answer which is not shown is not kept:
    // "unchanged" would then leave an older one on the screen.
    let shown: string | null = null;
    const loader = new Reloader((latest) => {
      const held = { tag: shown };
      return api.getUnlessHeld<T>(path, held).then(
        (d) => {
          if (!alive || !latest()) return;
          if (d !== UNCHANGED) {
            shown = held.tag;
            setData(d);
          }
          setError(null);
        },
        (e) => alive && latest() && setError(String(e.message ?? e)),
      );
    });
    reloader.current = loader;
    loader.now();
    return () => {
      alive = false;
      loader.stop();
      if (reloader.current === loader) reloader.current = null;
    };
  }, [path]);

  useEffect(() => {
    if (!path || live.length === 0) return;
    return onLive((e) => {
      if (live.includes(e.type)) reloader.current?.change();
    });
  }, [path, live.join(",")]);

  const reload = useCallback(() => reloader.current?.now(), []);
  const refresh = useCallback(() => reloader.current?.change(), []);
  // Nothing has come yet, neither data nor a reason why not: what follows waits (`Waits`).
  const waiting = !!path && data === null && error === null;
  return { data, error, reload, refresh, waiting };
}

// --- formatting -----------------------------------------------------------------

export function gb(mb: number | null | undefined) {
  if (mb == null) return "–";
  return mb >= 1024 ? `${(mb / 1024).toFixed(mb >= 10240 ? 0 : 1)} GiB` : `${mb} MiB`;
}

/** A file's size: KiB below one MiB, else MiB with one decimal. */
export function size(bytes: number) {
  return bytes < 1048576 ? `${Math.max(1, Math.round(bytes / 1024))} KiB` : `${(bytes / 1048576).toFixed(1)} MiB`;
}

export function pct(v: number | null | undefined) {
  return v == null ? "–" : `${Math.round(v)} %`;
}

export function speed(mbps: number | null | undefined) {
  if (!mbps) return "–";
  return mbps >= 1000 ? `${mbps / 1000} G` : `${mbps} M`;
}

/** The server writes a time in a sentence as UTC; the reader sees it in their own zone. */
export function inMyTime(text: string, lang: Lang) {
  return text.replace(/(\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC/g, (_, day, time) =>
    new Date(`${day}T${time}:00Z`).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" }));
}

export function when(iso: string | null | undefined, lang: Lang) {
  if (!iso) return "–";
  const d = new Date(iso);
  const diff = (Date.now() - d.getTime()) / 1000;
  const rtf = new Intl.RelativeTimeFormat(lang, { numeric: "auto" });
  if (Math.abs(diff) < 60) return rtf.format(-Math.round(diff), "second");
  if (Math.abs(diff) < 3600) return rtf.format(-Math.round(diff / 60), "minute");
  if (Math.abs(diff) < 86400) return rtf.format(-Math.round(diff / 3600), "hour");
  return d.toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" });
}

export function clock(iso: string, lang: Lang) {
  return new Date(iso).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// --- theme ------------------------------------------------------------------------

export type Theme = "system" | "light" | "dark";

export function applyTheme(theme: Theme) {
  const root = document.documentElement;
  if (theme === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
  try {
    localStorage.setItem("opstend.theme", theme);
  } catch {
    /* private mode */
  }
}

export function storedTheme(): Theme {
  try {
    return (localStorage.getItem("opstend.theme") as Theme) || "system";
  } catch {
    return "system";
  }
}

export function isDark() {
  const attr = document.documentElement.getAttribute("data-theme");
  if (attr) return attr === "dark";
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}
