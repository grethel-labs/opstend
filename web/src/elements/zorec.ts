// What Zorec gets of a page and what he can do on it (docs/design-element-system.md, section 8):
// the index as page data, marks, and the actions elements offer. The server decides again what
// of it reaches the language model (src/opstend/zorec/page.py).
import { personOnly } from "./person-only";
import { withoutTyped } from "./typed";
import type { ActionSpec, IndexEntry, MarkKind } from "./types";
import { ROOT, type PageView } from "./view";
import { t } from "./words";
import { reduced } from "../look/motion";

/** What Zorec asks for on a page; the server names it (`UiAction` in zorec/assistant.py). */
export interface Wanted {
  kind: "mark" | "invoke" | "highlight" | "fill";
  target: string;
  /** What to fill in; for `invoke` the input as JSON. */
  value: string;
  /** For a mark: why. */
  label: string;
  /** `invoke`: the action; `mark`: the kind of mark. */
  action?: string;
  /** Changes may be prepared: they end at their preview or their open confirmation. */
  changes?: boolean;
}

export type Did =
  | { did: "showed" | "used" | "filled"; thing: string }
  /** `later`: what became of the open question, when nothing was sent. */
  | { did: "waits"; thing: string; later?: Promise<Did | null> }
  | { did: "prepared"; thing: string; job: string }
  | { did: "refused"; thing: string; reason: string };

export interface PageData {
  route: string;
  params: Record<string, string>;
  title: string;
  index: object[];
}

/** How long Zorec points at something. */
const SHOWN_MS = 5000;
const wait = (ms: number) => new Promise((r) => window.setTimeout(r, ms));
const glide = () => (reduced() ? "auto" : "smooth") as ScrollBehavior;

/** Zorec's own window is no part of the page, and nothing he operates himself. */
const own = (id: string) => id === "zorec" || id.startsWith("zorec/");

// --- what he reads ---------------------------------------------------------------------

/** The page as data for a question. What was typed is only told as "filled" and its length
 * unless its author allows the value or the setting shares it, also where the page repeats it. */
export function pageContext(page: PageView, path: string, params: URLSearchParams, shareTyped: boolean): PageData {
  const clean = withoutTyped(shareTyped, (id) => page.spec(id)?.share === "value");
  return {
    route: `#${path}`,
    params: Object.fromEntries(params),
    title: clean(document.querySelector("#main h1")?.textContent ?? ""),
    index: page.index().filter(({ id }) => id !== ROOT && !own(id)).map((entry) => told(page, entry, shareTyped, clean)),
  };
}

function told(page: PageView, { value, actions, name, ...entry }: IndexEntry, shareTyped: boolean, clean: ReturnType<typeof withoutTyped>) {
  const spec = page.spec(entry.id);
  const share = spec?.share;
  const found = entry.kind === "row" || entry.kind === "node";
  // An id must stay whole to be of use; without one the server only counts the element.
  if (clean(entry.id, found) !== entry.id) return { id: "", kind: entry.kind, more: entry.more };
  const hidden = entry.kind === "secret" || entry.kind === "password" || share === "none";
  const typed = entry.kind === "field" || entry.kind === "setting" ? share !== "value" : share === "filled";
  return {
    ...entry, share, name: clean(name, found),
    ...(hidden || !value ? {} : typed && !shareTyped ? { filled: value.length } : { value: clean(value, found) }),
    ...(actions.length ? { actions: actionsOf(page, entry.id).map((action) => offer(action, clean)) } : {}),
    ...(spec && "disabled" in spec && spec.disabled ? { disabled: clean(spec.disabled) } : {}),
  };
}

const actionsOf = (page: PageView, id: string): ActionSpec[] => {
  const spec = page.spec(id);
  return spec && "actions" in spec ? spec.actions : [];
};

const offer = (action: ActionSpec, clean: (text: string) => string) => ({
  name: action.name, effect: action.effect,
  ...(personOnly(action) ? { by: "person" } : {}),
  ...(action.input?.enum ? { choices: action.input.enum.map((choice) => clean(String(choice))) } : {}),
});

// --- what he does ----------------------------------------------------------------------

/** Do one thing on the page and say what became of it. `onPoint` while he points at something. */
export async function act(page: PageView, wanted: Wanted, onPoint: (points: boolean) => void): Promise<Did> {
  const { target } = wanted;
  try {
    await page.ready();
  } catch (error) {
    // Pointing and filling in wait for their element by themselves.
    if (wanted.kind === "mark" || wanted.kind === "invoke") return refused(target, page.say((error as Error).message));
  }
  if (own(target)) return refused(target, page.say(t("There is no such element on this page.")));
  switch (wanted.kind) {
    case "mark": return mark(page, target, wanted.action as MarkKind, wanted.label, onPoint);
    case "invoke": return invoke(page, target, wanted.action ?? "", parsed(wanted.value), wanted.changes === true);
    case "highlight": return highlight(page, target, wanted.label, onPoint);
    case "fill": return fill(page, target, wanted.value);
  }
}

const refused = (thing: string, reason: string): Did => ({ did: "refused", thing, reason });

function mark(page: PageView, id: string, kind: MarkKind, why: string, onPoint: (points: boolean) => void): Did {
  const thing = page.find(id)?.name ?? id;
  if (!page.mark(id, kind, why || undefined)) return refused(thing, page.say(t("There is no such element on this page.")));
  nodeOf(id)?.scrollIntoView({ block: "center", behavior: glide() });
  onPoint(true);
  window.setTimeout(() => onPoint(false), SHOWN_MS);
  return { did: "showed", thing };
}

async function invoke(page: PageView, id: string, name: string, input: unknown, mayChange: boolean): Promise<Did> {
  const thing = page.find(id)?.name ?? id;
  const action = actionsOf(page, id).find((a) => a.name === name);
  if (action?.effect === "change" && !personOnly(action) && !mayChange) return refused(thing, page.say(t("Zorec prepares changes only in “Change” mode.")));
  const typed = action?.input?.type === "array" && typeof input === "string" ? input.split("\n") : input;
  const result = await page.invoke(id, name, typed);
  if (!result.ok) return refused(thing, result.reason);
  if (result.job) return { did: "prepared", thing, job: result.job };
  if (action?.effect === "change")
    return { did: "waits", thing, later: result.later?.then((ended) => (ended.ok ? null : refused(thing, ended.reason))) };
  if (action?.effect !== "draft" || !action.input) return { did: "used", thing };
  nodeOf(id)?.scrollIntoView({ block: "center", behavior: glide() });
  // Most forms mark what differs from the saved value themselves.
  if (page.find(id) && !page.find(id)!.marks.includes("edited")) page.mark(id, "edited", page.say(t("Zorec filled this in. Check it before you send it.")));
  return { did: "filled", thing };
}

/** The shorter way to point: an element by its id. */
async function highlight(page: PageView, id: string, label: string, onPoint: (points: boolean) => void): Promise<Did> {
  if (!(await until(() => page.find(id)))) return refused(label || id, page.say(t("There is no such element on this page.")));
  return mark(page, id, "important", label, onPoint);
}

/** The shorter way to fill in: a control by its id. */
async function fill(page: PageView, id: string, value: string): Promise<Did> {
  if (!(await until(() => page.find(id)))) return refused(id, page.say(t("There is no such element on this page.")));
  const actions = actionsOf(page, id);
  const set = actions.find((a) => a.effect === "draft" && a.input) ?? actions.find((a) => personOnly(a));
  return invoke(page, id, set?.name ?? "set", value, false);
}

const nodeOf = (id: string) => document.querySelector(`[data-el="${CSS.escape(id)}"]`);

function parsed(value: string): unknown {
  try {
    return value === "" ? undefined : JSON.parse(value);
  } catch {
    return value;
  }
}

/** A part may appear a little after its page stands still: its data comes later. */
async function until<T>(look: () => T | null | undefined, ms = 2500): Promise<T | null> {
  for (const end = Date.now() + ms; ; await wait(100)) {
    const found = look();
    if (found || Date.now() > end) return found ?? null;
  }
}
