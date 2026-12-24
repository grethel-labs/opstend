// The tour: Zorec walks over real pages and shows with the marks of the guide
// (docs/design-look.md, section 9). Going somewhere else ends it.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button, usePage } from "../elements";
import { go, useData, useT } from "../lib";
import { Typed } from "../look/Typed";
import { Figure } from "../look/zorec/Figure";
import "../pages/operations.css";

const START = "opstend:tour";
export const startTour = () => { window.dispatchEvent(new Event(START)); };

interface Step {
  path: string;
  /** The first of these that the page has is marked. */
  marks: string[];
  say: string;
}

const pathOf = (address: string) => address.split("?")[0];

export function Tour() {
  const t = useT();
  const page = usePage();
  const [at, setAt] = useState<number | null>(null);
  const card = useRef<HTMLElement>(null);
  const marked = useRef<string | null>(null);
  const { data: apps } = useData<{ id: string }[]>(at === null ? null : "/api/workloads", []);

  const app = apps?.[0]?.id;
  const steps: Step[] = [
    { path: "/", marks: ["ops/waits-box"], say: t("This waits for you. Every yellow note is a job only you can approve; nothing important changes without you.") },
    { path: "/", marks: ["ops/fleet"], say: t("This is your fleet: every machine, and in it what runs on it. A state word means: have a look.") },
    { path: "/", marks: ["ops/activity"], say: t("Here you see what was done, and by whom.") },
    { path: "/jobs", marks: ["all"], say: t("Every change takes the same way: preview, your approval, run, check. Here you see where each one stands.") },
    ...(app ? [{ path: `/apps/${app}?tab=config`, marks: ["config"], say: t("Settings can be filled in for you; what was changed is marked. Secrets you type yourself; their value is never given to Zorec.") }] : []),
    { path: "/", marks: ["nav/more", "nav/settings", "nav/operations"], say: t("Everything else is in the navigation. And you can always ask me. That was the tour.") },
  ];
  const step = at === null ? null : steps[Math.min(at, steps.length - 1)];

  const unmark = () => {
    if (marked.current) page.clear("guide", marked.current);
    marked.current = null;
  };
  const end = () => { unmark(); setAt(null); };

  useEffect(() => {
    const begin = () => setAt(0);
    window.addEventListener(START, begin);
    return () => window.removeEventListener(START, begin);
  }, []);

  // Going somewhere else than where the tour stands ends it.
  useEffect(() => {
    if (!step) return;
    const moved = () => { if (pathOf(window.location.hash.slice(1)) !== pathOf(step.path)) end(); };
    const keys = (e: KeyboardEvent) => { if (e.key === "Escape") end(); };
    window.addEventListener("hashchange", moved);
    window.addEventListener("keydown", keys);
    return () => {
      window.removeEventListener("hashchange", moved);
      window.removeEventListener("keydown", keys);
    };
  }, [step?.path, at]);

  useEffect(() => {
    if (!step) return undefined;
    let there = true;
    if (window.location.hash.slice(1) !== step.path) go(step.path);
    const show = async () => {
      for (const stop = performance.now() + 8000; there && performance.now() < stop; ) {
        await page.ready().catch(() => undefined);
        const id = step.marks.map((mark) => page.find(mark) ? mark : page.index().find((e) => e.id.startsWith(`${mark}/`) && e.kind === "section")?.id).find(Boolean);
        if (id && there) {
          unmark();
          if (page.mark(id, "important", undefined, "guide")) {
            marked.current = id;
            document.querySelector(`[data-el="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "start" });
            return;
          }
        }
        await new Promise((next) => setTimeout(next, 100));
      }
    };
    void show();
    return () => { there = false; };
  }, [at, app]);

  // The page scrolls above the card, which gets its own room.
  useLayoutEffect(() => {
    const root = document.documentElement;
    if (!step || !card.current) return undefined;
    root.toggleAttribute("data-touring", true);
    // Set at once for this step's text, and again when the card changes its size.
    const fit = () => root.style.setProperty("--tour-room", `${card.current!.offsetHeight + 12}px`);
    fit();
    const room = new ResizeObserver(fit);
    room.observe(card.current);
    return () => {
      room.disconnect();
      root.removeAttribute("data-touring");
      root.style.removeProperty("--tour-room");
    };
  }, [at]);

  useLayoutEffect(() => {
    if (at !== null) card.current?.querySelector<HTMLButtonElement>("[data-el='tour/next'], [data-el='tour/end']")?.focus();
  }, [at]);

  if (at === null || !step) return null;
  const last = at >= steps.length - 1;
  return (
    <aside ref={card} className="tour-card" role="dialog" aria-label={t("Tour")}>
      <Figure pose="points" size={64} />
      <div>
        <p className="muted small">{t("Tour · {step} of {total}", { step: Math.min(at, steps.length - 1) + 1, total: steps.length })}</p>
        <p className="tour-say"><Typed text={step.say} /></p>
        <div className="row">
          {at > 0 && <Button id="tour/back" name={t("Back")} effect="look" onPress={() => setAt(at - 1)} />}
          {!last && <Button id="tour/next" name={t("Next")} look="primary" effect="look" onPress={() => setAt(at + 1)} />}
          <Button id="tour/end" name={last ? t("Finish") : t("End")} look={last ? "primary" : "quiet"} effect="look" onPress={end} />
        </div>
      </div>
    </aside>
  );
}
