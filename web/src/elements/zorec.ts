// What Zorec gets of a page and what he can do on it (docs/design-element-system.md, section 8):
// the index as page data, marks, and the actions elements offer. The server decides again what
// of it reaches the language model (src/opstend/zorec/page.py).
import { personOnly } from "./person-only";
import { withoutTyped } from "./typed";
import type { ActionSpec, IndexEntry, MarkKind } from "./types";
import { ROOT, type PageView } from "./view";
import { t } from "./words";
import { acceptsFill, canFill, controlOf, find, glide, labelOf, oldParts, SHOWN_MS, spotlight, typeInto, wait, type OldParts } from "./zorec-old";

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
  | { did: "showed" | "used" | "filled" | "waits"; thing: string }
  | { did: "prepared"; thing: string; job: string }
  | { did: "refused"; thing: string; reason: string };

export interface PageData extends OldParts {
  route: string;
  params: Record<string, string>;
  title: string;
  index: object[];
}

/** Zorec's own window is no part of the page, and nothing he operates himself. */
const own = (id: string) => id === "zorec" || id.startsWith("zorec/");

// --- what he reads ---------------------------------------------------------------------

/** The page as data for a question. What was typed is only told as "filled" and its length
 * unless its author allows the value or the setting shares it, also where the page repeats it. */
export function pageContext(page: PageView, path: string, params: URLSearchParams, shareTyped: boolean): PageData {
  const clean = withoutTyped(shareTyped, (id) => page.spec(id)?.share === "value");
  const { elements, fields } = oldParts(shareTyped);
  return {
    route: `#${path}`,
    params: Object.fromEntries(params),
    title: clean(document.querySelector("#main h1")?.textContent ?? ""),
    index: page.index().filter(({ id }) => id !== ROOT && !own(id)).map((entry) => told(page, entry, shareTyped, clean)),
    elements: elements.filter(({ key }) => clean(key) === key).map((e) => ({ ...e, label: clean(e.label) })),
    fields: fields.map((f) => ({ ...f, label: clean(f.label), ...(f.value && !f.closed ? { value: clean(f.value) } : {}) })),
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
    // A page that has not moved may never stand still; the old search waits by itself.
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
  if (action?.effect === "change") return { did: "waits", thing };
  if (action?.effect !== "draft" || !action.input) return { did: "used", thing };
  nodeOf(id)?.scrollIntoView({ block: "center", behavior: glide() });
  // Most forms mark what differs from the saved value themselves.
  if (page.find(id) && !page.find(id)!.marks.includes("edited")) page.mark(id, "edited", page.say(t("Zorec filled this in. Check it before you send it.")));
  return { did: "filled", thing };
}

/** The older way to point: an element by its id or its `data-zorec`, or an old part of a page. */
async function highlight(page: PageView, key: string, label: string, onPoint: (points: boolean) => void): Promise<Did> {
  const known = () => (page.find(key) ? key : find(key)?.dataset.el);
  const node = await until(() => known() ?? find(key));
  const id = known();
  if (id) return mark(page, id, "important", label, onPoint);
  if (!(node instanceof HTMLElement)) return refused(label || key, page.say(t("There is no such element on this page.")));
  onPoint(true);
  spotlight(node, label, () => onPoint(false));
  return { did: "showed", thing: label || labelOf(node).slice(0, 60) };
}

/** The older way to fill in: a control by its id or the name of its field, or an old field. */
async function fill(page: PageView, key: string, value: string): Promise<Did> {
  const known = () => (page.find(key) ? key : null);
  const found = await until(() => known() ?? find(key));
  const id = known() ?? (found instanceof HTMLElement ? controlOf(found) : null);
  if (id) {
    const actions = actionsOf(page, id);
    const set = actions.find((a) => a.effect === "draft" && a.input) ?? actions.find((a) => personOnly(a));
    return invoke(page, id, set?.name ?? "set", value, false);
  }
  if (!(found instanceof HTMLElement)) return refused(key, page.say(t("There is no such element on this page.")));
  const thing = labelOf(found).slice(0, 60) || key;
  if (!canFill(found)) return refused(thing, page.say(t("Only you can fill this in.")));
  if (!acceptsFill(found, value)) return refused(thing, page.say(t("That is not one of the choices.")));
  await typeInto(found, value);
  return { did: "filled", thing };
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
