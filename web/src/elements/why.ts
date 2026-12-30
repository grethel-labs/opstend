// What a switched-off control answers when it is pressed: nothing happens, and the reason
// stands beside it. A control that says why stays within reach of keyboard, finger and screen
// reader (`aria-disabled`); this is the one place that keeps it from doing anything.
import type { MouseEvent } from "react";
import "./why.css";

/** The gap to the control and to the edge of the screen, in px. */
const GAP = 8;
/** How long it stands: a moment, and time to read each letter. */
const stands = (words: string) => 4000 + 60 * words.length;

let hide: (() => void) | null = null;

/** The click of a control that is off: a finger, Enter in a form, the space bar and a script
 * all come through here, and no form is sent, no box ticked, nothing around it pressed. */
export const refuse = (why: string) => (event: MouseEvent<HTMLElement>) => {
  event.preventDefault();
  event.stopPropagation();
  tell(event.currentTarget, why);
};

/** Show why beside the control, over everything else and without moving anything. */
function tell(control: HTMLElement, why: string) {
  hide?.();
  // In an open dialog, or a screen reader would not reach it: all outside of it is inert.
  const dialog = control.closest("dialog");
  const tip = document.createElement("div");
  tip.className = "why-off";
  tip.setAttribute("role", "status");
  (dialog ?? document.body).append(tip);
  // Safari before 17 has no popover: there it lies over the page by its place alone.
  if ("showPopover" in tip) {
    tip.popover = "manual";
    tip.showPopover();
  }
  // Written a frame later: what stands in a new place already is not read out.
  const written = requestAnimationFrame(() => {
    tip.textContent = why;
    place(tip, control);
  });

  const off = new AbortController();
  const listen = { capture: true, signal: off.signal };
  const gone = new MutationObserver(() => {
    if (!control.isConnected || control.getAttribute("aria-disabled") !== "true" || control.title !== why || (dialog && !dialog.open)) mine();
  });
  const timer = setTimeout(() => mine(), stands(why));
  const mine = () => {
    cancelAnimationFrame(written);
    clearTimeout(timer);
    off.abort();
    gone.disconnect();
    tip.remove();
    hide = null;
  };
  hide = mine;
  gone.observe(document.body, { subtree: true, childList: true, attributeFilter: ["aria-disabled", "title", "open"] });
  addEventListener("pointerdown", mine, listen);
  addEventListener("scroll", mine, listen);
  addEventListener("resize", mine, listen);
  addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    // This Escape is for the hint, not for the dialog below it.
    event.preventDefault();
    event.stopPropagation();
    mine();
  }, listen);
}

/** Above the control and flush with it, below it where there is no room, and always whole on what is seen. */
function place(tip: HTMLElement, control: HTMLElement) {
  const at = control.getBoundingClientRect();
  const { offsetWidth: width, offsetHeight: height } = tip;
  const seen = window.visualViewport ?? { offsetLeft: 0, offsetTop: 0, width: innerWidth, height: innerHeight };
  const within = (want: number, from: number, size: number, own: number) => Math.max(from + GAP, Math.min(want, from + size - own - GAP));
  const above = at.top - height - GAP;
  const top = above >= seen.offsetTop + GAP ? above : at.bottom + GAP;
  tip.style.left = `${within(at.left, seen.offsetLeft, seen.width, width)}px`;
  tip.style.top = `${within(top, seen.offsetTop, seen.height, height)}px`;
}
