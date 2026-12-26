// What every part of a page is, and what every part that does something is
// (docs/design-element-system.md, section 4). Types only.

/** Parts that show something. */
export type PartKind =
  | "page" | "section" | "dialog" | "fact" | "list" | "row" | "text" | "node" | "progress";

/** Parts that do something. The value of a `secret` or a `password` never enters the register. */
export type ControlKind =
  | "button" | "field" | "switch" | "choice" | "tab" | "link" | "setting" | "secret" | "password";

export type ElementKind = PartKind | ControlKind;
export type ElementState = "ok" | "warning" | "problem" | "busy" | "off" | "empty";

/** The outline of an element; its mark takes the same one. */
export type Shape = "box" | "pill" | "circle" | "row";

/** What every part of a page is. */
export interface ElementSpec {
  /** Stable and unique on the page, a path of short names: "config/username". Never an index
   * in a list, never a translated text. */
  id: string;
  kind: ElementKind;
  /** What a person calls it, in the reader's language. */
  name: string;
  state?: ElementState;
  /** What it shows, as text; never for a secret. */
  value?: string;
  /** What of the value may reach the language model. */
  share?: "value" | "filled" | "none";
}

/** What every part that does something is. */
export interface ControlSpec extends ElementSpec {
  kind: ControlKind;
  actions: ActionSpec[];
  /** Why it cannot be used right now, as a sentence. */
  disabled?: string;
}

/** look: changes what is shown. draft: changes what is typed, not saved. change: changes the
 * fleet or OpsTend, and ends as a job in preview or at the open confirmation. */
export type Effect = "look" | "draft" | "change";

export interface ActionSpec {
  /** "press" | "set" | "open" | "select" | a named one: "restart" */
  name: string;
  effect: Effect;
  /** Only a person may do it; Zorec never, not even as a preview. */
  by?: "person";
  input?: Schema;
  /** What `page.invoke` runs. For a `change` it returns the job in preview or opens the
   * confirmation; it never carries the change out. */
  run: (input?: unknown) => Promise<ActionResult>;
  /** The changing call behind the action, "POST /api/jobs/{}/approve": how an action that is
   * for a person only is recognised even when its author forgot `by`. */
  call?: string;
  /** For an asking call (elements/asking.ts): what is asked and where, as a sentence in the
   * reader's language. Without it the confirmation says what the call does in general. */
  asks?: string;
}

/** The JSON Schema subset the panel standard uses for the input of an action. */
export interface Schema {
  type: "object" | "string" | "number" | "integer" | "boolean" | "array";
  title?: string;
  description?: string;
  enum?: unknown[];
  properties?: Record<string, Schema>;
  required?: string[];
  items?: Schema;
}

export type ActionResult =
  /** `later`: how the open question ended, where Zorec asked it. */
  | { ok: true; job?: string; waits?: "confirmation"; later?: Promise<ActionResult> }
  | { ok: false; reason: string };

/** A list knows its rows from its data, not from what is drawn. */
export interface ListSpec extends ElementSpec {
  kind: "list";
  rows: Rows;
}

export interface Rows {
  count: number;
  /** The row at a place; asked only for the rows someone wants to see. */
  at: (place: number) => ElementSpec;
}

export type AnySpec = ElementSpec | ControlSpec | ListSpec;

export type MarkKind = "important" | "edited" | "missing" | "problem" | "new" | "done";
export type MarkOwner = "zorec" | "form" | "guide";

export interface Mark {
  kind: MarkKind;
  owner: MarkOwner;
  /** One sentence: shown as a tip and read to screen readers. */
  why?: string;
}

export interface IndexEntry {
  id: string;
  parent: string | null;
  kind: string;
  name: string;
  state?: string;
  value?: string;
  marks: string[];
  actions: { name: string; effect: string }[];
  /** A list: how many rows are not in the index. */
  more?: number;
}

export interface TreeEntry extends IndexEntry {
  children: TreeEntry[];
}

export interface Branch {
  under?: string;
  /** A list: the first row to give. */
  from?: number;
}
