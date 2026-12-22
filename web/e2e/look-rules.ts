// The rules of the look (docs/design-look.md, section 17) as checks of the page that is open.
// look-rules.spec.ts runs them over every page; whoever moves a page can call them alone.
import type { Page } from "@playwright/test";

export { sticksOut } from "./pages";

/** What breaks a rule: where (`button.btn`, in the frame `nav a`) and what is wrong with it there. */
export interface Finding {
  where: string;
  what: string;
}

/** What a finger cannot hit well: smaller than 44 by 44 px. A link inside a sentence is as
 * high as its line; a tick box counts with its label. */
export function smallTargets(page: Page): Promise<Finding[]> {
  return page.evaluate(() => {
    const found = [];
    for (const el of document.querySelectorAll<HTMLElement>("a[href], button, input, select, textarea, summary, [role=tab], [role=button], [role=switch]")) {
      if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) || el.closest("svg, [inert], .sr-only")) continue;
      if (el.tagName === "A" && getComputedStyle(el).display === "inline") continue;
      const label = el instanceof HTMLInputElement && ["checkbox", "radio"].includes(el.type) ? el.closest("label") : null;
      const { width, height } = (label ?? el).getBoundingClientRect();
      if (width && height && (width < 43.5 || height < 43.5)) {
        found.push({ where: (el.closest(".nav") ? "nav " : el.closest(".top") ? "top " : "") + el.tagName.toLowerCase() + (el.classList.length ? `.${el.classList[0]}` : ""), what: `${Math.round(width)} × ${Math.round(height)} px: ${(el.ariaLabel ?? el.textContent ?? "").trim().slice(0, 40)}` });
      }
    }
    return found;
  });
}

/** Text that is hard to read: too little contrast to what is behind it (4.5, large text 3), or
 * smaller than 12 px. */
export function contrast(page: Page): Promise<Finding[]> {
  return page.evaluate(() => {
    const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true })!;
    // The browser itself says what a colour is, whatever way it is written.
    const known = new Map<string, number[]>();
    const rgba = (colour: string) => {
      let value = known.get(colour);
      if (!value) {
        canvas.clearRect(0, 0, 1, 1);
        canvas.fillStyle = colour;
        canvas.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = canvas.getImageData(0, 0, 1, 1).data;
        known.set(colour, (value = [r, g, b, a / 255]));
      }
      return value;
    };
    const over = (top: number[], below: number[]) => [0, 1, 2].map((i) => top[i] * top[3] + below[i] * (1 - top[3])).concat(1);
    const light = (c: number[]) => [0.2126, 0.7152, 0.0722].reduce((sum, part, i) => {
      const v = c[i] / 255;
      return sum + part * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    }, 0);
    const behind = (el: Element) => {
      const grounds = [];
      for (let up: Element | null = el; up; up = up.parentElement) {
        const { backgroundColor, backgroundImage } = getComputedStyle(up);
        if (backgroundImage !== "none" && !up.matches("select, input")) return null; // a picture: not for a formula
        grounds.push(rgba(backgroundColor));
        if (grounds.at(-1)![3] === 1) break;
      }
      return grounds.reduceRight((below, top) => over(top, below), [255, 255, 255, 1]);
    };
    const found = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = walk.nextNode(); node; node = walk.nextNode()) {
      const el = node.parentElement!;
      if (!node.nodeValue!.trim() || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      // Drawings of a library, what only a reader hears, and what is switched off (WCAG 1.4.3 leaves it out).
      if (el.closest("svg, option, script, style, .sr-only, :disabled, [aria-disabled=true], [inert]")) continue;
      const style = getComputedStyle(el);
      const size = parseFloat(style.fontSize);
      const where = (el.closest(".nav") ? "nav " : el.closest(".top") ? "top " : "") + el.tagName.toLowerCase() + (el.classList.length ? `.${el.classList[0]}` : "");
      const words = node.nodeValue!.trim().slice(0, 40);
      if (size < 11.95) found.push({ where, what: `${size} px: ${words}` });
      const ground = behind(el);
      if (!ground) continue;
      const [a, b] = [light(over(rgba(style.color), ground)), light(ground)];
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
      if (ratio < (large ? 3 : 4.5)) found.push({ where, what: `contrast ${ratio.toFixed(2)}: ${words}` });
    }
    return found;
  });
}

/** What Zorec's figure lies on although it must stay free: the bars and what is to be saved. */
export function zorecCovers(page: Page): Promise<Finding[]> {
  return page.evaluate(() => {
    const zorec = document.querySelector(".zorec-fab");
    if (!zorec?.checkVisibility()) return [];
    const z = zorec.getBoundingClientRect();
    return [".tabbar", ".nav", ".top", ".saveband", ".savebar", ".cfg-band", ".tour"].flatMap((where) =>
      [...document.querySelectorAll(where)].filter((el) => el.checkVisibility()).flatMap((el) => {
        const b = el.getBoundingClientRect();
        const [w, h] = [Math.min(z.right, b.right) - Math.max(z.left, b.left), Math.min(z.bottom, b.bottom) - Math.max(z.top, b.top)];
        return w > 1 && h > 1 ? [{ where, what: `Zorec lies on ${Math.round(w)} × ${Math.round(h)} px of it` }] : [];
      }));
  });
}
