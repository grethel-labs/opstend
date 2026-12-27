// Holding a person on a page while something typed there is in no job yet: the address is put
// back and the page asks before it goes (parts/LeaveQuestion.tsx). Every way inside the app ends
// in a change of the hash: a link, a tab, back and forward, a move made by code. So it is caught
// there, once, before the router (`shownHash`) and every other listener. Reload and close are
// the browser's own (`beforeunload`).
//
// Every form with a save band signs in here (parts/SaveBand.tsx), so that several on one page
// make one question with one count.

/** One form with values that would be lost. */
export type Form = {
  count: number;
  /** The count in the words of its band. */
  summary: string;
  /** Whether what is typed is still there at this address (a hash, "#/…"). */
  stays: (hash: string) => boolean;
  /** Puts back what was typed, as "Discard" does. */
  drop: () => void;
};

/** The page and tab of an address: the part of it that decides what is on the screen. */
export const pageOf = (hash: string) => {
  const [path, query] = hash.replace(/^#/, "").split("?");
  return `${path || "/"}?${new URLSearchParams(query).get("tab") ?? ""}`;
};

const forms = new Set<Form>();
const listeners = new Set<() => void>();
let ask: ((to: string, leave: () => void) => void) | null = null;
let at = location.hash;
/** Where in the history the address `at` stands: each entry is numbered, so that back and
 * forward can be told apart and undone. */
let place: number = history.state?.place ?? 0;
history.replaceState({ ...history.state, place }, "");
let returning: (() => void) | null = null;
let passing = false;

/** What would be lost by going to `hash`; with null, by leaving the app. */
export const lostAt = (hash: string | null): Form[] => [...forms].filter((form) => form.count > 0 && (hash === null || !form.stays(hash)));
/** Nobody is held where nobody can ask. */
const held = (hash: string) => ask !== null && lostAt(hash).length > 0;

/** The hash the page is drawn for: the one a person is held on, until they are let go. */
export const shownHash = () => (!passing && held(location.hash) ? at : location.hash);

// Reload and close: only the browser's own question, it shows no words of a page.
const warn = (event: BeforeUnloadEvent) => {
  event.preventDefault();
  event.returnValue = "";
};

/** Tell that a form was added, taken away or counts differently. */
export function formsChanged() {
  if (lostAt(null).length) addEventListener("beforeunload", warn);
  else removeEventListener("beforeunload", warn);
  listeners.forEach((listener) => listener());
}

export function addForm(form: Form): () => void {
  forms.add(form);
  formsChanged();
  return () => {
    forms.delete(form);
    formsChanged();
  };
}

export function watchForms(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** A person chose to leave for `to`: what would be lost there is dropped now, not only once
 * the page hears that the address changed. Signed out first, so that nothing holds or warns
 * for it any more; a form signs in again when something new is typed. */
function dropAt(to: string) {
  const lost = lostAt(to);
  for (const form of lost) forms.delete(form);
  formsChanged();
  for (const form of lost) form.drop();
}

/** Who asks the person; there is one in the app. Returns how to stop. */
export function onLeave(asker: NonNullable<typeof ask>): () => void {
  ask = asker;
  return () => {
    if (ask === asker) ask = null;
  };
}

addEventListener("hashchange", (event) => {
  const known: number | undefined = history.state?.place;
  const now = known ?? place + 1; // an entry without a number is a new one, after this one
  if (known === undefined) history.replaceState({ ...history.state, place: now }, "");
  if (returning && location.hash === at) {
    const ask = returning;
    returning = null;
    event.stopImmediatePropagation(); // for everyone else the page never moved
    ask();
    return;
  }
  if (passing || !held(location.hash)) {
    passing = false;
    at = location.hash;
    place = now;
    return;
  }
  event.stopImmediatePropagation();
  const steps = now - place;
  const to = location.hash;
  const asker = ask!;
  const question = () => asker(to, () => {
    dropAt(to);
    passing = true;
    if (steps) history.go(steps);
    else location.hash = to;
  });
  if (steps) {
    returning = question;
    history.go(-steps);
  } else {
    history.replaceState(history.state, "", at || "#/"); // the entry was replaced, not added
    question();
  }
}, { capture: true });
