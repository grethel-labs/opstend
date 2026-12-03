// Zorec's gallery, generated from the code that draws him in the app:
//   node web/scripts/docs/zorec.mjs           writes docs/zorec*.md and docs/zorec/*.svg
//   node web/scripts/docs/zorec.mjs --check   fails when they no longer match the code
import { readFile } from "node:fs/promises";
import { LANGUAGES, say } from "./lang.mjs";
import { runnerImport } from "vite";
import { check, emit, finish, ROOT } from "./lib.mjs";

const { module: art } = await runnerImport(ROOT + "web/src/components/mascot/art.ts");
const appCss = await readFile(ROOT + "web/src/components/mascot/mascot.css", "utf8");

// A stand-alone SVG has no theme switch: follow the reader's system setting.
const css = appCss
  .replace(/^:root\[data-theme="dark"\][^{]*\{[^}]*\}\n/gm, "")
  .replaceAll(':root:not([data-theme="light"]) ', "");
// In the app short gestures play once; in the gallery they repeat with a pause.
const gesture = (names, part = "body") => names.map((name) => `.zorec-mascot[data-gesture="${name}"] .zorec-mascot-${part}`).join(",");
const mood = (name, part = ".zorec-mascot-body") => `.zorec-mascot[data-mood="${name}"] ${part}`;
const looped = {
  listening: [gesture(["listening"]), "0%,60%,100%{transform:none}78%{transform:translateY(1px) rotate(4deg)}"],
  cheer: [gesture(["answered"]), "0%,60%,100%{transform:none}66%{transform:scale(1.06,.92)}74%{transform:translateY(-6px) scale(.95,1.06) rotate(-3deg)}82%{transform:scale(1.05,.94)}90%{transform:translateY(-2px) rotate(2deg)}"],
  nod: [gesture(["ready"]), "0%,60%,76%,92%,100%{transform:none}68%,84%{transform:translateY(1.5px) scale(1.02,.95)}"],
  relief: [gesture(["recovered"]), "0%,55%,100%{transform:none}70%{transform:translateY(2.5px) scale(1.04,.95)}86%{transform:translateY(-3px) scale(.98,1.03)}"],
  shake: [gesture(["failed"]), "0%,66%,100%{transform:none}71%{transform:translateX(-3px) rotate(-3deg)}77%{transform:translateX(3px) rotate(3deg)}83%{transform:translateX(-2px) rotate(-1.5deg)}89%{transform:translateX(1px)}95%{transform:scale(1.04,.95)}"],
  puzzle: [gesture(["missing-data"]), "0%,100%{transform:none}25%,85%{transform:rotate(-6deg)}18%{transform:translateY(1px) rotate(-9deg)}"],
  ask: [gesture(["missing-data"], "ask"), "0%,15%{transform:scale(0);opacity:0}30%,85%{transform:none;opacity:1}100%{transform:scale(0);opacity:0}"],
  bump: [gesture(["limit"]), "0%,60%,100%{transform:none}70%{transform:translateX(2.5px)}76%{transform:translateX(-2px) rotate(-2deg)}86%{transform:translateX(1px)}"],
  droop: [gesture(["offline"]), "0%,100%{transform:none}30%,85%{transform:translateY(1.5px) rotate(3deg)}"],
  startle: [mood("critical"), "0%,60%,100%{transform:none}67%{transform:translateY(-3px) rotate(-4deg)}77%{transform:rotate(3deg)}87%{transform:rotate(-2deg)}"],
  rebound: [mood("recovered"), "0%,55%,100%{transform:none}70%{transform:translateY(2.5px) scale(1.04,.95)}86%{transform:translateY(-3px) scale(.98,1.03)}"],
  shy: [mood("embarrassed"), "0%,60%,100%{transform:none}80%{transform:translateY(2px) rotate(-5deg)}"],
};
const gallery = "@media (prefers-reduced-motion: no-preference){"
  + Object.entries(looped).map(([name, [selector, frames]]) => `@keyframes gallery-${name}{${frames}}${selector}{animation:gallery-${name} 2.6s ease-out infinite}`).join("")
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

// The page's own texts; their translations are in translations.json.
const PAGE = {
  title: "Zorec's gestures and moods",
  intro: "Zorec's face tells you what he is doing and how your systems are. The pictures are animated and generated from the code the app uses (`web/src/components/mascot/art.ts`). In the app you find the same overview under **Settings → Zorec & AI**.",
  gestures: "In the conversation", moods: "On the button in the corner",
  order: "When several things apply, the first one wins: more than one problem (critical) → one problem (offline or warning) → maintenance → working → your decision → healthy again → all quiet, then dozing.",
  motion: "With *reduced motion* turned on in the operating system, faces change without animation.",
};
const fileOf = (code) => (code === "en" ? "docs/zorec.md" : `docs/${code}/zorec.md`);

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

for (const { code } of LANGUAGES) {
  const catalog = code === "en" ? {} : JSON.parse(await readFile(`${ROOT}src/opstend/locales/${code}.json`, "utf8"));
  const t = (text) => {
    if (code === "en") return text;
    if (!(text in catalog)) throw new Error(`missing ${code} text: ${text}`);
    return catalog[text];
  };
  const here = code === "en" ? "" : "../";
  const others = LANGUAGES.map((l) => (l.code === code ? `**${l.name}**` : `[${l.name}](${here}${fileOf(l.code).slice(5)})`)).join(" · ");
  await emit(fileOf(code), [
    "<!-- Generated by web/scripts/docs/zorec.mjs – do not edit by hand. -->",
    `# ${say(PAGE.title, code)}`, "", others, "", say(PAGE.intro, code), "",
    `## ${say(PAGE.gestures, code)}`, "", grid(gestures, "gesture", t, `${here}zorec`), "",
    `## ${say(PAGE.moods, code)}`, "", grid(moods, "mood", t, `${here}zorec`), "", say(PAGE.order, code), "", say(PAGE.motion, code),
  ].join("\n"));
}
finish(check ? "Zorec gallery" : "Zorec gallery", "node web/scripts/docs/zorec.mjs");
