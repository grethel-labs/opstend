// A sentence that is typed very fast. All of it is there from the first frame: a screen
// reader gets it at once, and what is not typed yet only cannot be seen, so nothing moves.
import { useLayoutEffect, useRef } from "react";
import { reduced, typingTime } from "./motion";
import "./typed.css";

/** When `text` only grows (an answer that is streamed) the typing goes on where it was. */
export function Typed({ text }: { text: string }) {
  const on = useRef<HTMLSpanElement>(null);
  const off = useRef<HTMLSpanElement>(null);
  const last = useRef({ text: "", shown: 0 });

  useLayoutEffect(() => {
    const letters = Array.from(text);
    const grows = last.current.text !== "" && text.startsWith(last.current.text);
    const from = grows ? last.current.shown : 0;
    const show = (count: number) => {
      last.current = { text, shown: count };
      on.current!.textContent = letters.slice(0, count).join("");
      off.current!.textContent = letters.slice(count).join("");
    };
    let frame = 0;
    const stop = () => {
      cancelAnimationFrame(frame);
      for (const what of SKIP) document.removeEventListener(what, all, true);
    };
    const all = () => { stop(); show(letters.length); };
    if (reduced() || document.hidden || from >= letters.length) {
      show(letters.length);
      return undefined;
    }
    show(from);
    const start = performance.now();
    const time = typingTime(letters.length - from, grows);
    const step = () => {
      const part = Math.min(1, (performance.now() - start) / time);
      if (part === 1) return all();
      show(from + Math.floor(part * (letters.length - from)));
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    for (const what of SKIP) document.addEventListener(what, all, true);
    return stop;
  }, [text]);

  return (
    <span className="typed">
      <span className="typed-whole" aria-live="polite">{text}</span>
      <span aria-hidden="true"><span ref={on} /><span ref={off} className="typed-later" /></span>
    </span>
  );
}

/** A click or a key shows the rest; so does a page nobody sees. */
const SKIP = ["pointerdown", "keydown", "visibilitychange"] as const;
