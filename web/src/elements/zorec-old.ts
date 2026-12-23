// How Zorec sees and touches the parts of a page that are no elements yet: by the attribute
// `data-zorec` and by the names of form fields. The last page that moves takes this file along.
import { reduced } from "../look/motion";
import type { ControlKind } from "./types";

const CONTROLS: ControlKind[] = ["button", "field", "switch", "choice", "tab", "link", "setting", "secret", "password"];
/** Values out of a closed set, or numbers: they say nothing a person made up. */
const CLOSED = /^(checkbox|radio|number|range|date|time|month|week|datetime-local|color)$/;
/** What a label never takes along: what was typed, and what is shown to a person only. */
const UNSAID = "input, textarea, select, [data-zorec-private], .secret-value";

type Native = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

const isNative = (el: Element): el is Native => el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement;

function words(el: Element | null | undefined): string {
  if (!el) return "";
  const copy = el.cloneNode(true) as Element;
  for (const node of copy.querySelectorAll(UNSAID)) node.remove();
  return (copy.textContent ?? "").replace(/\s+/g, " ").trim();
}

export function labelOf(el: Element): string {
  const own = el.getAttribute("aria-label") || el.getAttribute("data-zorec-label");
  if (own) return own;
  if (el.matches(UNSAID) && !isNative(el)) return "";
  if (!isNative(el)) return words(el);
  const label = el.closest("label") ?? (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null);
  return words(label) || el.getAttribute("placeholder") || el.name;
}

/** The control of the element system a node belongs to, if its page has moved. */
export function controlOf(node: Element): string | null {
  const el = node.closest<HTMLElement>("[data-el]");
  return el && CONTROLS.includes(el.dataset.kind as ControlKind) ? el.dataset.el! : null;
}

export interface OldParts {
  elements: { key: string; label: string }[];
  fields: { name: string; label: string; closed?: true; value?: string; filled?: number }[];
}

export function oldParts(shareTyped: boolean): OldParts {
  const main = document.getElementById("main");
  const elements = [...(main?.querySelectorAll<HTMLElement>("[data-zorec]:not([data-el])") ?? [])]
    .slice(0, 40)
    .map((el) => ({ key: el.dataset.zorec!, label: labelOf(el) }));
  const fields = [...(main?.querySelectorAll<Native>("input[name], select[name], textarea[name]") ?? [])]
    .filter((el) => canFill(el) && !controlOf(el))
    .slice(0, 30)
    .map((el) => ({ name: el.name, label: labelOf(el), ...valueOf(el, shareTyped) }));
  return { elements, fields };
}

function valueOf(el: Native, shareTyped: boolean) {
  if (el instanceof HTMLInputElement && /^(checkbox|radio)$/.test(el.type)) return { closed: true as const, value: String(el.checked) };
  if (el instanceof HTMLSelectElement || CLOSED.test(el.type)) return { closed: true as const, value: el.value };
  return shareTyped ? { value: el.value } : { filled: el.value.length };
}

export function canFill(el: HTMLElement): boolean {
  return !el.closest("[data-zorec-private], [data-zorec-manual]") && !el.hasAttribute("readonly")
    && !el.hasAttribute("disabled")
    && (!(el instanceof HTMLInputElement) || !["password", "hidden"].includes(el.type));
}

export function acceptsFill(el: HTMLElement, value: string): boolean {
  const kind = el.getAttribute("data-zorec-kind");
  if (kind === "boolean") return value === "true" || value === "false";
  if (kind === "number") return value !== "" && Number.isFinite(Number(value));
  if (kind === "select" && el instanceof HTMLSelectElement) return Array.from(el.options).some((option) => option.value === value);
  return true;
}

export function find(key: string): HTMLElement | null {
  const esc = CSS.escape(key);
  return document.querySelector<HTMLElement>(`#main [data-zorec="${esc}"]`)
    ?? document.querySelector<HTMLElement>(`#main [name="${esc}"]`)
    ?? document.getElementById(key);
}

export const wait = (ms: number) => new Promise((r) => window.setTimeout(r, ms));
export const glide = () => (reduced() ? "auto" : "smooth") as ScrollBehavior;

/** Show a part of the page for a while; `onEnd` when it is over. */
export function spotlight(el: HTMLElement, label: string, onEnd: () => void) {
  el.scrollIntoView({ block: "center", behavior: glide() });
  const ring = document.createElement("div");
  ring.className = "zorec-spot";
  const tip = document.createElement("div");
  tip.className = "zorec-tip";
  tip.textContent = label;
  if (label) ring.appendChild(tip);
  document.body.appendChild(ring);
  const place = () => {
    const r = el.getBoundingClientRect();
    Object.assign(ring.style, { top: `${r.top - 6}px`, left: `${r.left - 6}px`, width: `${r.width + 12}px`, height: `${r.height + 12}px` });
  };
  place();
  const timer = window.setInterval(place, 50);
  window.setTimeout(() => {
    window.clearInterval(timer);
    onEnd();
    ring.classList.add("out");
    window.setTimeout(() => ring.remove(), 400);
  }, SHOWN_MS);
}

/** How long Zorec points at something. */
export const SHOWN_MS = 5000;

/** Type into a React-controlled field so its state updates like a real input. */
export async function typeInto(el: HTMLElement, value: string) {
  el.scrollIntoView({ block: "center", behavior: glide() });
  el.focus();
  if (el instanceof HTMLInputElement && el.type === "checkbox") {
    const want = value === "true";
    if (el.checked !== want) el.click();
  } else if (el instanceof HTMLSelectElement) {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
    setter?.call(el, value);
    el.dispatchEvent(new Event("change", { bubbles: true }));
  } else if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    const proto = el instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    const step = Math.max(1, Math.ceil(value.length / 24));
    for (let i = Math.min(step, value.length); i < value.length + step; i += step) {
      setter?.call(el, value.slice(0, i));
      el.dispatchEvent(new Event("input", { bubbles: true }));
      await wait(25);
    }
  }
  el.classList.add("zorec-filled");
  window.setTimeout(() => el.classList.remove("zorec-filled"), 4000);
}
