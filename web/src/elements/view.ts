// The page as code and Zorec see it: `page.index()`, `page.mark()`, `page.invoke()` and the
// others (docs/design-element-system.md, "The index"). It joins the register with the nodes
// of the document; React only enters elements into it.
import { inking } from "../look/easel";
import { ASKING } from "./asking";
import { keep, show, WORDS } from "./marks";
import { personOnly } from "./person-only";
import { Register } from "./register";
import { treeOf } from "./entries";
import type { ActionResult, ActionSpec, AnySpec, Branch, IndexEntry, MarkKind, MarkOwner, TreeEntry } from "./types";
import { announce, t } from "./words";

/** The id of the page itself, the first entry of the index. It takes no mark. */
export const ROOT = "page";
/** Marks what of a page is not drawn yet (elements/turns.tsx). */
export const LATER = "data-later";
/** How long `ready` waits at most, in milliseconds. */
const PATIENCE = 3000;

export class PageLoading extends Error {
  /** `waited`: what was still to come, so that a failed run says why. */
  constructor(waited = "") {
    super(waited ? `The page is still loading: ${waited}.` : "The page is still loading.");
  }
}

/** A call of Zorec that only asks, waiting for a person to say yes. */
export interface Question {
  id: string;
  action: string;
  name: string;
  sentence: string;
  input: unknown;
  /** The page it was asked on. */
  path: string;
  settle: (result: ActionResult) => void;
}

const path = (hash: string) => hash.replace(/^#/, "").split("?")[0];

const frame = () => new Promise<unknown>((next) => (document.hidden ? setTimeout(next, 50) : requestAnimationFrame(next)));

export class PageView {
  /** Translates a text into the reader's language; English until the app says otherwise. */
  say: (text: string) => string = (text) => text;

  private register = new Register<Element>((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0);
  private holds = 0;
  private address = location.hash;
  /** The open question of Zorec, if there is one. */
  question: Question | null = null;
  private watching = new Set<() => void>();

  // --- what the hook uses ---------------------------------------------------------------

  /** An element appears. Returns how it leaves. */
  enter(spec: AnySpec, parent: string | null, node: Element): () => void {
    const leave = this.register.add(spec, parent, node);
    if (this.register.marksOn(spec.id).length) this.draw(spec.id);
    return () => {
      show(node, spec.id, [], this.say);
      leave();
      // Gone for good, not only drawn anew: nobody is asked about what is not there.
      if (this.question?.id === spec.id) void frame().then(() => this.question?.id === spec.id && !this.register.spec(spec.id) && this.drop());
      if (this.register.marksOn(spec.id).length) this.draw(spec.id); // a twin takes its place
    };
  }

  update(spec: AnySpec, node: Element) {
    this.register.update(node, spec);
    keep(node);
  }

  /** Something on the page still waits for its first data. Returns how to say it has come. */
  hold(): () => void {
    this.holds++;
    let held = true;
    return () => {
      if (held) this.holds--;
      held = false;
    };
  }

  /** The address changed: the marks of Zorec and of the guide belong to the page a person left. */
  moved() {
    const left = path(this.address) !== path(location.hash);
    this.address = location.hash;
    if (!left) return;
    this.clear("zorec");
    this.clear("guide");
    this.drop();
  }

  // --- the index -------------------------------------------------------------------------

  /** Everything on the page, parents before children; or `under` one element. */
  index = (branch?: Branch): IndexEntry[] => {
    const all = this.register.index(branch);
    if (typeof document === "undefined" || !document.querySelector(`[${LATER}]`)) return all;
    const gone = new Set<string>(); // parents come before their children
    return all.filter((entry) => {
      const out = this.later(entry.id) || (entry.parent !== null && gone.has(entry.parent));
      if (out) gone.add(entry.id);
      return !out;
    });
  };

  private later(id: string): boolean {
    return !!this.register.place(id)?.closest(`[${LATER}]`);
  }

  /** The same as a tree: each entry with its `children`. */
  tree = (branch?: Branch & { depth?: number }): TreeEntry | null => {
    if (typeof document === "undefined" || !document.querySelector(`[${LATER}]`)) return this.register.tree(branch);
    const { depth, ...under } = branch ?? {};
    return treeOf(this.index(under), depth);
  };

  find = (id: string): IndexEntry | undefined => (this.later(id) ? undefined : this.register.find(id));

  /** What an element says about itself, more than the index holds: what its actions take, what
   * of its value may go to the language model. */
  spec = (id: string): AnySpec | undefined => this.register.spec(id);

  /** Ids two elements carry at once: a mistake of the page, looked for by the tests. */
  twice = (): string[] => this.register.twice;

  /** When the page has drawn its address, its first data is there, one frame has passed without
   * anything entering, leaving or changing, and the pen has drawn what is on screen. Fails with
   * `PageLoading` after 3 seconds if the page is not there; a pen still at work does not fail it,
   * and a hidden page, which the browser does not draw, is not waited for. */
  ready = async (): Promise<void> => {
    const end = performance.now() + PATIENCE;
    let there = false;
    const first = this.register.changes;
    let frames = 0;
    for (let before = -1; performance.now() < end; frames++) {
      const now = this.register.changes;
      there = now === before && this.settled();
      if (there && (document.hidden || !inking())) return;
      before = this.settled() ? now : -1;
      await frame();
    }
    if (!there) throw new PageLoading(this.waitedFor(this.register.changes - first, frames));
  };

  /** What keeps `ready` from answering, in words for a failed test. */
  private waitedFor(changes: number, frames: number) {
    const loading = document.querySelectorAll('[data-testid="loading"]').length;
    return [
      this.holds && `${this.holds} part(s) still hold the page`,
      loading && `${loading} "Loading" shown`,
      this.address !== location.hash && `the page stands at ${this.address}, the address is ${location.hash}`,
      `${changes} change(s) of elements in ${frames} frame(s) at ${location.hash}`,
    ].filter(Boolean).join("; ");
  }

  /** Whether the page has drawn its address and holds its first data. */
  settled() {
    // Pages that are no elements yet show their waiting with this one component.
    return this.holds === 0 && this.address === location.hash && !document.querySelector('[data-testid="loading"]');
  }

  // --- marks ------------------------------------------------------------------------------

  /** Mark an element. Returns whether there is one with this id. */
  mark = (id: string, kind: MarkKind, why?: string, owner: MarkOwner = "zorec"): boolean => {
    const spec = this.register.spec(id);
    if (!spec || id === ROOT || this.later(id) || !(kind in WORDS)) return false;
    this.register.mark(id, { kind, owner, why });
    // What stands in a closed group is opened, or the mark would not be seen.
    for (let box = this.register.place(id)?.closest("details"); box; box = box.parentElement?.closest("details")) box.open = true;
    this.draw(id);
    if (owner === "zorec") announce(`${spec.name}: ${why ?? this.say(WORDS[kind])}`);
    return true;
  };

  /** Take the marks of one owner away: all of them, those on one element, or one kind on it. */
  clear = (owner: MarkOwner, id?: string, kind?: MarkKind): void => {
    for (const from of this.register.clear(owner, id, kind)) this.draw(from);
  };

  /** Bring an element into view and mark it, for a link that points at it. */
  reveal = (id: string): boolean => {
    const node = this.register.place(id);
    if (!node || !this.mark(id, "important", undefined, "guide")) return false;
    node.scrollIntoView({ block: "center" });
    return true;
  };

  private draw(id: string) {
    const node = this.register.place(id);
    if (node) show(node, id, this.register.marksOn(id), this.say);
  }

  // --- the question before an asking call -----------------------------------------------------

  watch = (tell: () => void) => {
    this.watching.add(tell);
    return () => { this.watching.delete(tell); };
  };

  private put(question: Question | null) {
    this.question = question;
    for (const tell of this.watching) tell();
  }

  private settle(result: ActionResult) {
    const open = this.question;
    this.put(null);
    open?.settle(result);
  }

  private drop() {
    if (this.question) this.settle({ ok: false, reason: this.say(t("The page changed. Nothing was sent.")) });
  }

  /** A person's answer to the open question. */
  answer = async (yes: boolean): Promise<ActionResult> => {
    const open = this.question;
    if (!open) return { ok: false, reason: this.say(t("There is no such element on this page.")) };
    this.put(null);
    const spec = this.register.spec(open.id);
    const found = spec && "actions" in spec ? spec.actions.find((a) => a.name === open.action) : undefined;
    let result: ActionResult;
    if (!yes) result = { ok: false, reason: this.say(t("You did not allow it. Nothing was sent.")) };
    // The yes was given to one sentence: where it now asks for something else, nothing goes out.
    else if (!found || path(location.hash) !== open.path || this.sentence(found) !== open.sentence) result = { ok: false, reason: this.say(t("The page changed. Nothing was sent.")) };
    else if (spec && "disabled" in spec && spec.disabled) result = { ok: false, reason: spec.disabled };
    else result = await this.run(found, open.input);
    open.settle(result);
    return yes ? result : { ok: true };
  };

  /** What is asked and where, as the question says it. */
  private sentence(action: ActionSpec): string {
    return action.asks ?? this.say((action.call !== undefined && ASKING[action.call]) || "");
  }

  private run(action: ActionSpec, input: unknown): Promise<ActionResult> {
    return Promise.resolve()
      .then(() => action.run(input))
      .catch((error: unknown) => ({ ok: false as const, reason: error instanceof Error ? error.message : String(error) }));
  }

  // --- actions ----------------------------------------------------------------------------

  /** Do what an element offers, as Zorec: never what is for a person only, and a change only
   * up to its preview or its open confirmation. */
  invoke = async (id: string, action: string, input?: unknown): Promise<ActionResult> => {
    const refuse = (reason: string): ActionResult => ({ ok: false, reason: this.say(reason) });
    const spec = this.register.spec(id);
    if (!spec || this.later(id)) return refuse(t("There is no such element on this page."));
    const found = "actions" in spec ? spec.actions.find((a) => a.name === action) : undefined;
    if (!found) return refuse(t("This element does not offer that."));
    const forPerson = personOnly(found);
    if (forPerson) return refuse(forPerson);
    if ("disabled" in spec && spec.disabled) return { ok: false, reason: spec.disabled };
    // While a person reads the question, Zorec changes nothing it could be about.
    if (this.question && found.effect !== "look") return refuse(t("Another question is open. Answer it first."));
    if (found.call !== undefined && ASKING[found.call] !== undefined) {
      let settle: Question["settle"] = () => undefined;
      const later = new Promise<ActionResult>((done) => { settle = done; });
      this.put({ id, action, input, name: spec.name, sentence: this.sentence(found), path: path(location.hash), settle });
      return { ok: true, waits: "confirmation", later };
    }
    try {
      const result = await found.run(input);
      if (found.effect === "change" && result.ok && !result.job && !result.waits)
        return refuse(t("This change showed neither a preview nor a confirmation."));
      // React draws what an action changed in its own time: two frames later the index says it too.
      await frame();
      await frame();
      return result.ok ? result : refuse(result.reason);
    } catch (error) {
      return { ok: false, reason: error instanceof Error ? error.message : String(error) };
    }
  };
}
