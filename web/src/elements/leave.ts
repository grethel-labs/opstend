// Holding a person on a page: the address is put back and the page asks before it goes
// (parts/LeaveGuard.tsx). Every way inside the app ends in a change of the hash: a link, a tab,
// back and forward, a move made by code. So it is caught there, once, before the router
// (`shownHash`) and every other listener. Reload and close are the browser's own (`beforeunload`).

type Hold = { stays: (hash: string) => boolean; ask: (leave: () => void) => void };

let hold: Hold | null = null;
let at = location.hash;
/** Where in the history the address `at` stands: each entry is numbered, so that back and
 * forward can be told apart and undone. */
let place: number = history.state?.place ?? 0;
history.replaceState({ ...history.state, place }, "");
let returning: (() => void) | null = null;
let passing = false;

/** The hash the page is drawn for: the one a person is held on, until they are let go. */
export const shownHash = () => (hold && !passing && !hold.stays(location.hash) ? at : location.hash);

/** Hold the person while `stays` says no to where they go. Returns how to let go. */
export function holdAddress(stays: Hold["stays"], ask: Hold["ask"]): () => void {
  const mine = { stays, ask };
  hold = mine;
  return () => {
    if (hold === mine) hold = null;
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
  if (!hold || passing || hold.stays(location.hash)) {
    passing = false;
    at = location.hash;
    place = now;
    return;
  }
  event.stopImmediatePropagation();
  const steps = now - place;
  const to = location.hash;
  const { ask } = hold;
  const question = () => ask(() => {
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
