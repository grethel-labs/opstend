import { useEffect } from "react";
import { renderMascot, type Gesture, type MoodName } from "./art";
import "./mascot.css";
import "./box.css";

export function Mascot({ gesture = "neutral", mood, size = 36, follow = false, idle }: {
  gesture?: Gesture; mood?: MoodName; size?: number; follow?: boolean; idle?: boolean;
}) {
  // Static markup built from the fixed catalogs; no text from users or the server goes in.
  return (
    <span className="mascot" style={{ width: size, height: size }} aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: renderMascot(gesture, { mood, follow, idle: idle ?? true, size }) }} />
  );
}

const GAZE_RADIUS = 160;
/** How far down the figure his eyes are; it stands on legs, so they are above its middle. */
const EYES = 54 / 86;

/** The eyes of the corner button follow a mouse that comes close. Mount once. */
export function useGaze(paused: boolean) {
  useEffect(() => {
    const able = window.matchMedia("(any-pointer: fine) and (any-hover: hover) and (prefers-reduced-motion: no-preference)");
    let frame = 0;
    let point: { x: number; y: number } | undefined;
    const target = () => document.querySelector<SVGElement>("[data-zorec-follow]");
    const reset = () => {
      cancelAnimationFrame(frame);
      frame = 0;
      point = undefined;
      const el = target();
      el?.style.removeProperty("--zorec-gaze-x");
      el?.style.removeProperty("--zorec-gaze-y");
      el?.removeAttribute("data-gazing");
    };
    const look = () => {
      frame = 0;
      const el = target();
      if (!el || !point) return reset();
      const box = el.getBoundingClientRect();
      const dx = point.x - (box.left + box.width / 2);
      const dy = point.y - (box.top + box.height * EYES);
      const distance = Math.hypot(dx, dy);
      if (distance > GAZE_RADIUS) return reset();
      const scale = Math.max(90, distance);
      el.style.setProperty("--zorec-gaze-x", `${((dx * 4) / scale).toFixed(2)}px`);
      el.style.setProperty("--zorec-gaze-y", `${((dy * 3) / scale).toFixed(2)}px`);
      el.setAttribute("data-gazing", "");
    };
    const move = (e: PointerEvent) => {
      if (e.pointerType !== "mouse" || !able.matches || paused) return;
      point = { x: e.clientX, y: e.clientY };
      if (!frame) frame = requestAnimationFrame(look);
    };
    document.addEventListener("pointermove", move, { passive: true });
    document.documentElement.addEventListener("pointerleave", reset);
    window.addEventListener("blur", reset);
    return () => {
      document.removeEventListener("pointermove", move);
      document.documentElement.removeEventListener("pointerleave", reset);
      window.removeEventListener("blur", reset);
      reset();
    };
  }, [paused]);
}
