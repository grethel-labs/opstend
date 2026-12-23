// Zorec's sixteen poses with the whole body, and which one he takes. That follows from the
// state of the app and never from a clock (docs/design-look.md, section 10). A pose is never
// the only carrier of a message: the same stands in the name of the figure or beside it.
import type { Gesture, MoodName } from "../../components/mascot/art";
import type { CABLES } from "./cable";
import { MOODS } from "./moods";

const GEAR = "M-1.5-7h3l.6 2.3 1.2.7 2.3-.6 1.5 2.6-1.7 1.6v1.4l1.7 1.6-1.5 2.6-2.3-.6-1.2.7L1.5 7h-3l-.6-1.7-1.2-.7-2.3.6-1.5-2.6 1.7-1.6V-.4L-7.1-2l1.5-2.6 2.3.6 1.2-.7Z";
const gear = (place: string, turn = "") => `<g transform="${place}"><g class="z-gear${turn}"><path d="${GEAR}"/><circle r="2"/></g></g>`;
const paper = (d: string, more = "") => `<path class="z-fill" d="${d}"/><path d="${d}${more}"/>`;

/** The sign above him, as SVG. */
export const SIGNS = {
  ear: '<path d="M0 18a12 12 0 0 0 0 16M-6 13a19 19 0 0 0 0 26"/>',
  dots: '<circle cx="40" cy="-8" r="2.2" class="z-dot"/><circle cx="48" cy="-13" r="2.8" class="z-dot second"/><circle cx="58" cy="-17" r="3.6" class="z-dot third"/>',
  board: '<path class="z-fill" d="M40-21h14v15H40z"/><path d="M42-21h-2v15h14v-15h-2m-10-2h10v4H42Zm1 8h8m-8 4h6"/>',
  gears: gear("translate(43 -14)") + gear("translate(56 -9) scale(.64)", " back"),
  list: paper("M38-23h17v18H38z", "m3 5 1.5 1.5 3-3m3 1.5h4m-11.5 5 1.5 1.5 3-3m3 1.5h4"),
  check: '<path d="m37-13 7 7 11-15" stroke-width="3.2"/><path d="M58-9v5m-2.5-2.5h5M33-22v4m-2-2h4" class="z-spark"/>',
  warning: paper("M46-22a1.4 1.4 0 0 1 2.4 0l8 13a1.2 1.2 0 0 1-1 1.9H39a1.2 1.2 0 0 1-1-1.9Z", "M47-18v4m0 3h.01"),
  "no-signal": '<path d="M37-18a15 15 0 0 1 20 0m-16 4a9 9 0 0 1 12 0m-8 4a4 4 0 0 1 4 0m-2 4h.01M38-23 56-6"/>',
  drop: paper("M52-21c4 5 5 7 5 9a5 5 0 0 1-10 0c0-2 1-4 5-9Z"),
  lock: '<path class="z-fill" d="M39-14h16v10H39z"/><path d="M42-14v-3a5 5 0 0 1 10 0v3m-13 0h16v10H39zm8 4v2"/>',
  wrench: '<path d="M50-22a5 5 0 0 0-6 6L36-8l3 3 8-8a5 5 0 0 0 6-6l-4 2-2-2Zm5 11 3 5m-4-1h4"/>',
  sleep: '<path d="M38-14h7l-7 7h7" class="z-z"/><path d="M49-22h8l-8 8h8" class="z-z second"/>',
} as const;

export interface Pose {
  /** The strokes of his eyes; they come from his faces (components/mascot/art.ts). */
  eyes: string;
  /** How far he leans, in degrees. */
  tilt: number;
  cable?: keyof typeof CABLES;
  sign?: keyof typeof SIGNS;
}

const SMILE = "m20 30 4-5 4 5m8 0 4-5 4 5";

export const POSES = {
  calm: { eyes: "M24 25v6m16-6v6", tilt: 0 },
  waves: { eyes: SMILE, tilt: -5, cable: "waves" },
  listens: { eyes: "M26 24v8m16-8v8", tilt: 7, sign: "ear" },
  thinks: { eyes: "M24 24h5m10 0h5", tilt: -4, sign: "dots" },
  "looks-up": { eyes: "M23 26v4m16-4v4", tilt: 4, cable: "looks" },
  points: { eyes: "M30 25v6m14-6v6", tilt: 0, cable: "points" },
  waits: { eyes: "M25 23v8m14-8v8", tilt: 0, cable: "holds", sign: "board" },
  works: { eyes: "m21 26 7 2m8 0 7-2", tilt: 0, cable: "plugged", sign: "gears" },
  checks: { eyes: "M24 25v6m13-3h6", tilt: 3, sign: "list" },
  done: { eyes: SMILE, tilt: 0, sign: "check" },
  problem: { eyes: "m20 25 7 4m17-4-7 4", tilt: -3, sign: "warning" },
  offline: { eyes: "M21 30h6m10 0h6", tilt: 5, cable: "hangs", sign: "no-signal" },
  "own-mistake": { eyes: "M21 28q3 3 6 0m10 0q3 3 6 0", tilt: -6, cable: "knotted", sign: "drop" },
  "looks-away": { eyes: "M15 26v4m9-4v4", tilt: -8, sign: "lock" },
  maintenance: { eyes: "M23 26v4m16-4v4", tilt: 0, sign: "wrench" },
  dozes: { eyes: "M20 28q4 4 8 0m8 0q4 4 8 0", tilt: 8, sign: "sleep" },
} as const satisfies Record<string, Pose>;

export type PoseName = keyof typeof POSES;

/** What is going on, as far as the figure in the corner shows it. */
export interface Going {
  mood: MoodName;
  /** A question to him runs. */
  asks: boolean;
  /** The person types into a field he must not see. */
  secret: boolean;
  /** He shows something on the page. */
  points: boolean;
  /** The page is the network, where he looks around too. */
  looks: boolean;
  /** The first visit of the day, and the person has not done anything yet. */
  greets: boolean;
}

export function cornerPose({ mood, asks, secret, points, looks, greets }: Going): PoseName {
  if (secret) return "looks-away";
  if (points) return "points";
  if (asks) return "thinks";
  if (mood !== "quiet") return MOODS[mood].pose;
  return greets ? "waves" : looks ? "looks-up" : "calm";
}

/** The pose for what happens in a conversation with him. */
const TALK: Record<Gesture, PoseName> = {
  neutral: "calm", listening: "listens", thinking: "thinks", scanning: "looks-up", executing: "works", "awaiting-approval": "waits",
  verifying: "checks", answered: "done", ready: "done", recovered: "done", failed: "problem", "missing-data": "listens", limit: "problem",
  offline: "offline", setup: "calm", selection: "looks-up", "awaiting-download": "looks-up", embarrassed: "own-mistake",
};
export const windowPose = (gesture: Gesture): PoseName => TALK[gesture];
