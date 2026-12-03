/**
 * Zorec's face: one SVG, many gestures and moods.
 *
 * This file is the single source for the app, the gesture gallery in the settings
 * and the generated documentation (`node web/scripts/docs/zorec.mjs`). It has no
 * dependencies so the documentation generator can load it on its own.
 */

/** Marks a text for the translation catalogs; it is translated where it is shown. */
const t = (text: string) => text;

/** Gestures: what Zorec is doing in a conversation. */
export const GESTURES = {
  neutral: { title: t("Calm"), when: t("Nothing is being asked. It blinks, winks now and then and drifts a little.") },
  listening: { title: t("Listening"), when: t("The chat is open and waits for your question.") },
  thinking: { title: t("Thinking"), when: t("The language model or the rules work on your question.") },
  scanning: { title: t("Looking around"), when: t("It runs a command that only reads.") },
  executing: { title: t("Doing"), when: t("It runs a command that changes something, or acts in the app: opens pages, points, fills in and draws.") },
  "awaiting-approval": { title: t("Waiting for you"), when: t("A command or a job waits for your approval.") },
  verifying: { title: t("Checking"), when: t("OpsTend verifies the result of a job you approved.") },
  answered: { title: t("Answered"), when: t("The answer is there.") },
  ready: { title: t("Ready"), when: t("A job succeeded, or a model passed its connection test.") },
  recovered: { title: t("Recovered"), when: t("A job was rolled back and the previous state is restored.") },
  failed: { title: t("Failed"), when: t("A command or a job failed.") },
  "missing-data": { title: t("Information missing"), when: t("It cannot answer with what it knows, for example without a language model.") },
  limit: { title: t("Limit reached"), when: t("A command is blocked, a permission is missing or the model declined.") },
  offline: { title: t("Offline"), when: t("The language model or the OpsTend server cannot be reached.") },
  setup: { title: t("Not set up"), when: t("AI is off; Zorec answers with rules until you add a model.") },
  selection: { title: t("Comparing models"), when: t("The automatic model search is testing models.") },
  "awaiting-download": { title: t("Waiting for a download"), when: t("Prepared for downloading local models; the app does not use it yet.") },
  embarrassed: { title: t("Own mistake"), when: t("Zorec itself failed while working on your request.") },
} as const;

/** Moods: the state of your systems, shown on the button in the corner. */
export const MOODS = {
  quiet: { title: t("All quiet"), when: t("Nothing needs attention. Its eyes follow the mouse nearby.") },
  sleepy: { title: t("Dozing"), when: t("After 45 seconds without anything happening it dozes off; the mouse wakes it.") },
  warning: { title: t("Warning"), when: t("Exactly one problem is open.") },
  critical: { title: t("Critical"), when: t("More than one independent problem is open.") },
  offline: { title: t("Something is offline"), when: t("The one open problem is a host or service that is down.") },
  working: { title: t("Working"), when: t("A job is running or being verified.") },
  approval: { title: t("Your decision"), when: t("A job waits for your approval.") },
  maintenance: { title: t("Maintenance"), when: t("Updates or upgrades are being installed.") },
  recovered: { title: t("Healthy again"), when: t("For 15 seconds after the last open problem is solved.") },
  embarrassed: { title: t("Own mistake noticed"), when: t("Together with the gesture of the same name.") },
} as const;

export type Gesture = keyof typeof GESTURES;
export type MoodName = keyof typeof MOODS;

const openEyes = "M24 25v6m16-6v6";
const smilingEyes = "m20 30 4-5 4 5m8 0 4-5 4 5";
const faces: Partial<Record<Gesture, string>> = {
  listening: "M26 24v8m16-8v8",
  thinking: "M25 28h5m10 0h5",
  answered: smilingEyes,
  "missing-data": "M20 28h7m13 0h0",
  limit: "M23 28h3m5 0h2m5 0h3",
  offline: "M21 30h6m10 0h6",
  setup: "M21 26v6m16-7v7",
  verifying: "M24 25v6m13-3h6",
  scanning: "M23 26v4m16-4v4",
  selection: "M20 25v6m20-6v6",
  "awaiting-download": "M23 23v5m18-5v5",
  failed: "m20 25 7 4m17-4-7 4",
  ready: openEyes,
  "awaiting-approval": "M23 26v4m16-4v4",
  executing: openEyes,
  recovered: smilingEyes,
  embarrassed: "M21 28q3 3 6 0m10 0q3 3 6 0",
};

function gear(x: number, y: number, scale: number) {
  return `<g transform="translate(${x} ${y}) scale(${scale})"><g class="zorec-gear"><path d="M-1.5-7h3l.6 2.3 1.2.7 2.3-.6 1.5 2.6-1.7 1.6v1.4l1.7 1.6-1.5 2.6-2.3-.6-1.2.7L1.5 7h-3l-.6-1.7-1.2-.7-2.3.6-1.5-2.6 1.7-1.6V-.4L-7.1-2l1.5-2.6 2.3.6 1.2-.7Z"/><circle r="2"/></g></g>`;
}

const moodSymbols: Partial<Record<MoodName, string>> = {
  sleepy: '<path d="M38-16h8l-8 8h8m2-12h9l-9 9h9"/>',
  warning: '<path d="M46-22a1.4 1.4 0 0 1 2.4 0l8 13a1.2 1.2 0 0 1-1 1.9H39a1.2 1.2 0 0 1-1-1.9Z"/><path d="M47-18v4m0 3h.01"/>',
  critical: '<path d="M43-22v10m0 4h.01m8-14v10m0 4h.01" stroke-width="2.9"/>',
  working: `${gear(43, -15, 1)}${gear(55, -11, 0.64)}`,
  approval: '<path d="M42-21h-2v15h14v-15h-2m-10-2h10v4H42Zm1 8h8m-8 4h6"/>',
  maintenance: '<path d="M50-22a5 5 0 0 0-6 6L36-8l3 3 8-8a5 5 0 0 0 6-6l-4 2-2-2Zm5 11 3 5m-4-1h4"/>',
  recovered: '<path d="m38-14 6 6 10-13m1 10v5m-2.5-2.5h5"/>',
  offline: '<path d="M37-18a15 15 0 0 1 20 0m-16 4a9 9 0 0 1 12 0m-8 4a4 4 0 0 1 4 0m-2 4h.01M38-23 56-6"/>',
  embarrassed: '<path d="m43-22-5 5 5 5m-5-5h12a5 5 0 0 1 0 10h-5m10-15v4m-2-2h4"/>',
};
const moodFaces: Partial<Record<MoodName, string>> = {
  sleepy: "M20 28q4 4 8 0m8 0q4 4 8 0",
  warning: "M23 24v7m17-4v4",
  critical: "M24 23v9m16-9v9",
  working: "m21 26 7 2m8 0 7-2",
  approval: "M25 23v8m14-8v8",
  recovered: smilingEyes,
  offline: faces.offline,
  embarrassed: faces.embarrassed,
};
/** The mood a gesture brings with it when none is given. */
const gestureMoods: Partial<Record<Gesture, MoodName>> = {
  thinking: "working", verifying: "working", scanning: "working", executing: "working",
  failed: "warning", "missing-data": "warning", limit: "warning",
  offline: "offline", "awaiting-approval": "approval", recovered: "recovered", embarrassed: "embarrassed",
};

const eyePaths = Object.entries(faces).map(([name, path]) => `<path data-face="${name}" d="${path}"/>`).join("");
const symbols = Object.entries(moodSymbols).map(([name, symbol]) => `<g data-mood-symbol="${name}">${symbol}</g>`).join("");
const moodEyePaths = Object.entries(moodFaces).map(([name, path]) => `<path data-mood-face="${name}" d="${path}"/>`).join("");

export type RenderOptions = { mood?: MoodName; follow?: boolean; idle?: boolean; size?: number };

/** The mascot as SVG markup. Only names from the catalogs above reach the output. */
export function renderMascot(gesture: Gesture = "neutral", { mood, follow = false, idle = follow, size = 40 }: RenderOptions = {}): string {
  const pose: Gesture = Object.hasOwn(GESTURES, gesture) ? gesture : "neutral";
  const applied = mood ?? gestureMoods[pose];
  const moodAttribute = applied && Object.hasOwn(MOODS, applied) ? ` data-mood="${applied}"` : "";
  return `<svg class="zorec-mascot" viewBox="0 0 64 64" width="${Math.round(size)}" height="${Math.round(size)}" aria-hidden="true" focusable="false" data-gesture="${pose}"${follow ? " data-zorec-follow" : ""}${idle ? " data-zorec-idle" : ""}${moodAttribute}><rect class="zorec-mascot-tile" x="1" y="1" width="62" height="62" rx="13"/><g class="zorec-mascot-body"><path class="zorec-mascot-shell" d="M15 12h34a9 9 0 0 1 9 9v22l-8 8H14l-8-8V21a9 9 0 0 1 9-9Z" stroke-width="2.5" stroke-linejoin="round"/><rect class="zorec-mascot-screen" x="10" y="16" width="44" height="25" rx="5"/><rect class="zorec-mascot-port" x="42" y="44" width="8" height="4" rx="2"/><g class="zorec-mascot-gaze"><g class="zorec-mascot-eyes" fill="none" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"><g data-face="neutral"><path class="zorec-mascot-wink" d="M24 25v6"/><path d="M40 25v6"/></g>${eyePaths}${moodEyePaths}</g></g><g class="zorec-mascot-marks" fill="none" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path data-face="thinking" d="M21 34h1m26 0h1" stroke-width="2" opacity=".6"/><path data-face="setup" d="M43 20v6m-3-3h6"/><path data-face="verifying" d="M19 21h-4v4m30 10h4v-4"/><path class="zorec-mascot-scan" data-face="scanning" d="M15 34h34" stroke-width="2" opacity=".6"/><path data-face="selection" d="m31 32 2 2 3-3"/><path data-face="awaiting-download" d="M32 28v7m-3-3 3 3 3-3" stroke-width="1.8"/><path data-face="awaiting-approval" d="M30 35h4"/><path class="zorec-mascot-ask" data-face="missing-data" d="M30.4 21.4a2.6 2.6 0 1 1 3.4 2.5c-.9.3-1.2.9-1.2 1.7m0 2.6h.01" stroke-width="1.8"/></g><path class="zorec-mascot-sweat" d="M53 19q-5 6-5 8a5 5 0 0 0 10 0q0-2-5-8Z"/><g class="zorec-mascot-notes"><path d="M50 3.5v6.2a1.7 1.7 0 1 1-1.2-1.6M50 3.5l3.2 1.3"/><path d="M14.5 5.5v4.6a1.5 1.5 0 1 1-1-1.4"/></g><g class="zorec-mascot-cheeks"><ellipse cx="20" cy="34.5" rx="4.5" ry="2.3"/><ellipse cx="44" cy="34.5" rx="4.5" ry="2.3"/></g></g><g class="zorec-mood-bubble" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round"><rect x="32" y="-28" width="30" height="27" rx="9"/><circle cx="48" cy="2.8" r="2.7"/><circle cx="43" cy="8.4" r="1.6"/>${symbols}</g></svg>`;
}
