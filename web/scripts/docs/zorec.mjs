// Zorec's gallery, generated from the code that draws him in the app:
//   node web/scripts/docs/zorec.mjs           writes docs/zorec*.md and docs/zorec/*.svg
//   node web/scripts/docs/zorec.mjs --check   fails when they no longer match the code
import { readFile } from "node:fs/promises";
import { runnerImport } from "vite";
import { check, emit, finish, ROOT } from "./lib.mjs";

const { module: art } = await runnerImport(ROOT + "web/src/components/mascot/art.ts");
const appCss = await readFile(ROOT + "web/src/components/mascot/mascot.css", "utf8");
const german = JSON.parse(await readFile(ROOT + "src/opstend/locales/de.json", "utf8"));

// A stand-alone SVG has no theme switch: follow the reader's system setting.
const css = appCss
  .replace(/^:root\[data-theme="dark"\][^{]*\{[^}]*\}\n/gm, "")
  .replaceAll(':root:not([data-theme="light"]) ', "");
// In the app short gestures play once; in the gallery they repeat with a pause.
const looped = {
  listening: ["listening", "0%,60%,100%{transform:none}78%{transform:translateY(1px) rotate(4deg)}"],
  acknowledge: [":is(answered,ready,recovered)", "0%,64%,100%{transform:none}76%{transform:translateY(-5px)}90%{transform:translateY(1px)}"],
  shake: ["failed", "0%,70%,100%{transform:none}76%{transform:translateX(-2.5px)}83%{transform:translateX(2px)}90%{transform:translateX(-1px)}"],
};
const selectors = (pose) => (pose.startsWith(":is(") ? pose.slice(4, -1).split(",") : [pose])
  .map((name) => `.zorec-mascot[data-gesture="${name}"] .zorec-mascot-body`).join(",");
const gallery = "@media (prefers-reduced-motion: no-preference){"
  + Object.entries(looped).map(([name, [pose, frames]]) => `@keyframes gallery-${name}{${frames}}${selectors(pose)}{animation:gallery-${name} 2.6s ease-out infinite}`).join("")
  + ".zorec-mascot-scan,.zorec-mascot[data-gesture] .zorec-mascot-port{animation-iteration-count:infinite!important}}";

function standalone(gesture, mood) {
  const outside = mood !== undefined; // moods show their bubble above the face, as on the corner button
  const svg = art.renderMascot(gesture, { mood, idle: true, follow: outside, size: 96 });
  const box = outside ? 'viewBox="-2 -31 68 97" width="96" height="137"' : 'viewBox="-3 -3 73 70" width="100" height="96"';
  return svg
    .replace(/viewBox="0 0 64 64" width="\d+" height="\d+" aria-hidden="true" focusable="false"/, `xmlns="http://www.w3.org/2000/svg" ${box}`)
    // HTML allows attributes without a value; an SVG file does not.
    .replace(/ (data-zorec-(?:follow|idle))(?=[ >])/g, ' $1=""')
    .replace(/(<svg[^>]*>)/, `$1<style><![CDATA[${css}${gallery}]]></style>`);
}

const lang = {
  en: {
    file: "docs/zorec.md", images: "zorec", other: "[Deutsch](de/zorec.md)", title: "Zorec's gestures and moods",
    intro: "Zorec's face tells you what he is doing and how your systems are. The pictures are animated and generated from the code the app uses (`web/src/components/mascot/art.ts`). In the app you find the same overview under **Settings → Zorec & AI**.",
    gestures: "In the conversation", moods: "On the button in the corner",
    order: "When several things apply, the first one wins: more than one problem (critical) → one problem (offline or warning) → maintenance → working → your decision → healthy again → all quiet, then dozing.",
    motion: "With *reduced motion* turned on in the operating system, faces change without animation.",
  },
  de: {
    file: "docs/de/zorec.md", images: "../zorec", other: "[English](../zorec.md)", title: "Zorecs Gesten und Stimmungen",
    intro: "Zorecs Gesicht zeigt, was er gerade tut und wie es deinen Systemen geht. Die Bilder sind animiert und werden aus dem Code erzeugt, den auch die App benutzt (`web/src/components/mascot/art.ts`). In der App findest du dieselbe Übersicht unter **Einstellungen → Zorec und KI**.",
    gestures: "Im Gespräch", moods: "Am Knopf unten rechts",
    order: "Trifft mehreres zu, gewinnt das erste: mehr als ein Problem (kritisch) → ein Problem (offline oder Warnung) → Wartung → Arbeit läuft → deine Entscheidung → wieder gesund → alles ruhig, danach Dösen.",
    motion: "Ist im Betriebssystem *Bewegung reduzieren* eingeschaltet, wechseln die Gesichter ohne Animation.",
  },
};

function grid(entries, kind, t, images, columns = 3) {
  const cells = entries.map(([name, text]) =>
    `<td width="${Math.floor(100 / columns)}%" align="center" valign="top"><img src="${images}/${kind}-${name}.svg" width="${kind === "mood" ? 96 : 100}" alt="${t(text.title)}"><br><b>${t(text.title)}</b><br><code>${name}</code><br>${t(text.when)}</td>`);
  const rows = [];
  for (let i = 0; i < cells.length; i += columns) rows.push(`<tr>\n${cells.slice(i, i + columns).join("\n")}\n</tr>`);
  return `<table>\n${rows.join("\n")}\n</table>`;
}

const gestures = Object.entries(art.GESTURES);
const moods = Object.entries(art.MOODS);
for (const [name] of gestures) await emit(`docs/zorec/gesture-${name}.svg`, standalone(name, undefined));
for (const [name] of moods) await emit(`docs/zorec/mood-${name}.svg`, standalone(name === "embarrassed" ? "embarrassed" : "neutral", name));

for (const [code, page] of Object.entries(lang)) {
  const t = (text) => {
    if (code === "en") return text;
    if (!(text in german)) throw new Error(`missing German text: ${text}`);
    return german[text];
  };
  await emit(page.file, [
    "<!-- Generated by web/scripts/docs/zorec.mjs – do not edit by hand. -->",
    `# ${page.title}`, "", page.other, "", page.intro, "",
    `## ${page.gestures}`, "", grid(gestures, "gesture", t, page.images), "",
    `## ${page.moods}`, "", grid(moods, "mood", t, page.images), "", page.order, "", page.motion,
  ].join("\n"));
}
finish(check ? "Zorec gallery" : "Zorec gallery", "node web/scripts/docs/zorec.mjs");
