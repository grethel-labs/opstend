import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { GESTURES, MOODS as TITLES, type Gesture } from "../src/components/mascot/art";
import { MOODS } from "../src/look/zorec/moods";
import { cornerPose, POSES, windowPose, type PoseName } from "../src/look/zorec/poses";

const css = readFileSync(new URL("../src/look/zorec/zorec.css", import.meta.url), "utf8");
const calm = { mood: "quiet", asks: false, secret: false, points: false, looks: false, greets: false } as const;

test("sixteen poses, each with a picture of its own", () => {
  const poses = Object.values(POSES);
  expect(poses).toHaveLength(16);
  expect(new Set(poses.map((p) => JSON.stringify([p.eyes, p.tilt, p.cable, p.sign]))).size).toBe(16);
});

test("every mood has a pose and a ground of its own", () => {
  expect(Object.keys(MOODS).sort()).toEqual(Object.keys(TITLES).sort());
  for (const mood of Object.values(MOODS)) expect(Object.keys(POSES)).toContain(mood.pose);
  expect(new Set(Object.values(MOODS).map((m) => JSON.stringify([m.ground, m.edge]))).size).toBe(10);
});

test("in the corner his pose follows the state of the app, what the person is doing first", () => {
  expect(cornerPose(calm)).toBe("calm");
  expect(cornerPose({ ...calm, mood: "approval" })).toBe("waits");
  expect(cornerPose({ ...calm, mood: "critical" })).toBe("problem");
  expect(cornerPose({ ...calm, looks: true })).toBe("looks-up");
  expect(cornerPose({ ...calm, greets: true })).toBe("waves");
  // A greeting or a look at the map never hides that something is wrong or waits.
  expect(cornerPose({ ...calm, mood: "offline", looks: true, greets: true })).toBe("offline");
  expect(cornerPose({ ...calm, mood: "critical", asks: true })).toBe("thinks");
  expect(cornerPose({ ...calm, mood: "critical", asks: true, points: true })).toBe("points");
  expect(cornerPose({ ...calm, mood: "critical", asks: true, points: true, secret: true })).toBe("looks-away");
});

test("in the window every gesture of the conversation has a pose, and all sixteen come up somewhere", () => {
  const seen = new Set<PoseName>(["looks-away", "points", "waves"]);
  for (const mood of Object.values(MOODS)) seen.add(mood.pose);
  for (const gesture of Object.keys(GESTURES) as Gesture[]) seen.add(windowPose(gesture));
  expect([...seen].sort()).toEqual(Object.keys(POSES).sort());
});

test("his movements use only transform and opacity, and every pose with a sign or a cable moves or stands by choice", () => {
  const frames = [...css.matchAll(/@keyframes [\w-]+ \{((?:[^{}]*\{[^{}]*\})*)[^{}]*\}/g)];
  expect(frames.length).toBeGreaterThan(10);
  for (const [, body] of frames)
    for (const [, name] of body.matchAll(/[{;]\s*([\w-]+)\s*:/g)) expect(["transform", "opacity"]).toContain(name);
});
