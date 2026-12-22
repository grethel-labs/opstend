// What marks say to a screen reader and where it is kept in the document.

/** Names an English text for the catalogs of the other languages; `page.say` translates it
 * when it is shown. */
export const t = (text: string) => text;

let next = 0;
let shelf: HTMLElement | null = null;
let voice: HTMLElement | null = null;

function corner(live: boolean) {
  const box = document.createElement("div");
  box.className = "mark-words";
  if (live) box.setAttribute("role", "status");
  else box.hidden = true;
  return document.body.appendChild(box);
}

/** The node that holds what a mark says; the element points at it with aria-describedby. */
export function sentence() {
  const words = document.createElement("span");
  words.id = `mark-${next++}`;
  shelf ??= corner(false);
  return shelf.appendChild(words);
}

const unsaid: string[] = [];

/** Say something once to a screen reader; what is said in one go is read in one go. */
export function announce(text: string) {
  if (unsaid.push(text) > 1) return;
  queueMicrotask(() => {
    voice ??= corner(true);
    voice.textContent = unsaid.splice(0).slice(0, 5).join(" ");
  });
}
