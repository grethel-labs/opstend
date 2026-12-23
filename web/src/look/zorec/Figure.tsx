// Zorec as a whole figure, drawn by the pen of the app: shell, screen and port, the eyes as
// clean strokes, the cable from his port and a sign above him.
import { useLayoutEffect, useRef } from "react";
import type { MoodName } from "../../components/mascot/art";
import { hang, type Budget } from "../easel";
import { enter } from "../motion";
import { draw, markup, trace } from "../pen";
import { CABLES, ENDS, type Cable } from "./cable";
import { MOODS } from "./moods";
import { POSES, SIGNS, type Pose, type PoseName } from "./poses";
import "./zorec.css";

const SHELL = "M15 12h34a9 9 0 0 1 9 9v22l-8 8H14l-8-8V21a9 9 0 0 1 9-9Z";
const SCREEN = "M15 16h34a5 5 0 0 1 5 5v15a5 5 0 0 1-5 5H15a5 5 0 0 1-5-5V21a5 5 0 0 1 5-5Z";
const PORT = "M42 44h8v4h-8Z";

const kept = new Map<PoseName, string>();

/** The figure in a pose, as SVG. Everything in it is from here, nothing from outside. */
function figure(name: PoseName): string {
  let svg = kept.get(name);
  if (svg) return svg;
  const pose: Pose = POSES[name];
  const cable: Cable | undefined = pose.cable && CABLES[pose.cable];
  svg = `<g class="z-body"><g transform="rotate(${pose.tilt} 32 34)">`
    + (cable ? `<g class="z-cable">${markup(trace(cable.way, { seed: 21, rough: 0.6 }))}${cable.end ? ENDS[cable.end] : ""}</g>` : "")
    + `<path class="z-wash" d="${SHELL}"/><g class="z-shell">${markup(trace(SHELL, { seed: 11, rough: 0.7, fill: "hachure", gap: 3.4 }))}</g>`
    + `<g class="z-screen">${markup(trace(SCREEN, { seed: 12, rough: 0.5, fill: "solid" }))}</g>`
    + `<g class="z-port">${markup(trace(PORT, { seed: 13, rough: 0.4, fill: "solid" }))}</g>`
    + `<path class="z-eyes" d="${pose.eyes}"/></g></g>`
    + (pose.sign ? `<g class="z-sign">${SIGNS[pose.sign]}</g>` : "");
  kept.set(name, svg);
  return svg;
}

/** `follow`: his eyes follow a mouse that comes near (components/mascot/Mascot.tsx). */
export function Figure({ pose, size, follow = false }: { pose: PoseName; size: number; follow?: boolean }) {
  const ref = useRef<HTMLSpanElement>(null);
  const before = useRef(pose);
  useLayoutEffect(() => {
    if (before.current === pose) return;
    before.current = pose;
    enter(ref.current!, "pose");
  }, [pose]);
  return (
    <span ref={ref} className="zorec-stands" style={{ width: size, height: size }} aria-hidden="true">
      <svg className="zorec-figure" data-pose={pose} data-zorec-follow={follow ? "" : undefined} viewBox="-10 -26 86 86" focusable="false" dangerouslySetInnerHTML={{ __html: figure(pose) }} />
    </span>
  );
}

/** Grounds are few, and never go without their drawing because a page is full of outlines. */
const GROUNDS: Budget = { limit: 40, used: 0 };

/** The figure on the round ground that says the mood. `size` is that of the ground. */
export function OnGround({ mood, pose = MOODS[mood].pose, size, follow }: { mood: MoodName; pose?: PoseName; size: number; follow?: boolean }) {
  const ref = useRef<HTMLSpanElement>(null);
  const before = useRef(mood);
  const { ground, edge } = MOODS[mood];
  useLayoutEffect(() => {
    const on = ref.current!;
    const changed = before.current !== mood;
    before.current = mood;
    const leave = hang({
      on, budget: GROUNDS,
      paths: (width, height) => [
        ...draw("circle", width, height, { ...ground, seed: 7, single: edge === "dashed" }),
        ...(edge === "double" ? draw("inner-circle", width, height, { seed: 8 }) : []),
      ],
      drawn: () => undefined,
    });
    if (changed) enter(on, "ground");
    return leave;
  }, [mood]);
  return (
    <span className="zorec-ground" data-mood={mood} data-edge={edge} style={{ width: size, height: size }}>
      <span ref={ref} className="zorec-drawn" aria-hidden="true" />
      <Figure pose={pose} size={Math.round(size * 0.76)} follow={follow} />
    </span>
  );
}
