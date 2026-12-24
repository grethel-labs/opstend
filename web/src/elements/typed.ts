// What a person typed on this page comes back in its texts: a label "May read apps/<name>/", a
// summary, a list of what was added. It is remembered here until they leave the page, so that
// none of it goes to Zorec's language model unless they share it. The server gets it only where it
// stands in the page's address (a search), and shortens that to its length (zorec/page.py).

const NOT_TYPED = /^(checkbox|radio|number|range|date|time|month|week|datetime-local|color|file)$/;
/** The sign may stand around a field or on the field itself. */
const SECRET = "[type=password], [data-zorec-private], [data-zorec-private] *, [data-kind=secret], [data-kind=secret] *, [data-kind=password], [data-kind=password] *";
/** Below this a text is everywhere by chance. */
const SHORTEST = 3;
/** A shorter text counts only as a whole word: "app" is not taken out of "application". */
const LONG = 6;

interface Typed { text: string; secret: boolean; search: boolean; /** The element it was typed into. */ id?: string }

const typed = new Map<Element, Typed>();
let where = "";

document.addEventListener("input", ({ target: el }) => {
  if (!(el instanceof HTMLTextAreaElement || (el instanceof HTMLInputElement && !NOT_TYPED.test(el.type)))) return;
  if (el.closest(".zorec")) return; // his own window: the question is meant for him
  stay();
  typed.set(el, {
    text: el.value, id: el.closest<HTMLElement>("[data-el]")?.dataset.el, search: el.type === "search",
    secret: typed.get(el)?.secret === true || el.matches(SECRET),
  });
}, true);

/** What was typed counts until the person opens another page. */
function stay() {
  const path = window.location.hash.split("?")[0];
  if (where !== path) typed.clear();
  where = path;
}

/** Takes what was typed out of a text of the page. `open`: this element may show its value.
 * What a search found is the inventory and not typed: `found` says a text is part of it. */
export function withoutTyped(shareTyped: boolean, open: (id: string) => boolean): (text: string, found?: boolean) => string {
  stay();
  const patterns = [...typed.values()]
    .filter(({ secret, id }) => secret || !(shareTyped || (id && open(id))))
    .flatMap(({ text, search }) => text.split(/[\n,]/).map((part) => ({ part: part.trim(), search })))
    .filter(({ part }) => part.length >= SHORTEST && /[^\s_-]/.test(part)) // a line of dashes says nothing
    .sort((a, b) => b.part.length - a.part.length)
    .map(({ part, search }) => ({ search, pattern: patternOf(part) }));
  return (text, found) => patterns.reduce((left, { search, pattern }) => (found && search ? left : left.replace(pattern, "…")), text);
}

/** Also as it is written in a name or an address: "My app" as "my-app". */
function patternOf(part: string) {
  const words = part.split(/[\s_-]+/).filter(Boolean).map((word) => word.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&"));
  const text = words.join("[\\s_-]*");
  return new RegExp(part.length < LONG ? `(?<![\\p{L}\\p{N}])${text}(?![\\p{L}\\p{N}])` : text, "giu");
}
