// Build the annotated user guide (docs/guide/, not committed) from the running app.
//
//   node web/scripts/docs/ui-guide.mjs              screenshots with numbered marks, de + en
//   node web/scripts/docs/ui-guide.mjs --text-only  only the pages, for checking the site
//
// It starts its own demo, so build the web app first (npm run build).
import { spawn } from "node:child_process";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { ROOT } from "./lib.mjs";
import { areas, framing, openView, views } from "./guide-pages.mjs";

const textOnly = process.argv.includes("--text-only");
const OUT = `${ROOT}docs/guide`;
const german = JSON.parse(await readFile(`${ROOT}src/opstend/locales/de.json`, "utf8"));
const LANGS = {
  de: {
    locale: "de-DE", title: "Anleitung", other: "en",
    note: "Die Bilder entstehen bei jeder Veröffentlichung neu aus der aktuellen App (Demo-Daten). Jede Nummer im Bild ist darunter erklärt.",
  },
  en: {
    locale: "en-US", title: "User guide", other: "de",
    note: "The pictures are made from the current app (demo data) at every release. Each number in a picture is explained below it.",
  },
};

/** Number each element: an outline and a badge, inside its dialog if it is in one. */
async function annotate(page, elements) {
  for (const [i, element] of elements.entries()) {
    await element.evaluate((el, number) => {
      const box = el.getBoundingClientRect();
      const host = el.closest("dialog") ?? document.body;
      const ring = document.createElement("div");
      ring.className = "guide-mark";
      Object.assign(ring.style, {
        position: "fixed", left: `${box.left - 4}px`, top: `${box.top - 4}px`, width: `${box.width + 8}px`, height: `${box.height + 8}px`,
        border: "3px solid #e11d74", borderRadius: "10px", zIndex: 2147483646, pointerEvents: "none",
      });
      const badge = document.createElement("div");
      badge.textContent = String(number);
      // Marks at the edge of the window keep their number inside it.
      Object.assign(badge.style, {
        position: "absolute", left: `${Math.max(-14, 6 - box.left)}px`, top: `${Math.max(-14, 6 - box.top)}px`, width: "28px", height: "28px", borderRadius: "50%",
        background: "#e11d74", color: "white", font: "700 15px/28px system-ui, sans-serif", textAlign: "center",
        boxShadow: "0 2px 6px rgb(0 0 0 / 35%)",
      });
      ring.appendChild(badge);
      host.appendChild(ring);
    }, i + 1);
  }
}

async function startDemo(port) {
  const demo = spawn("uv", ["run", "opstend", "demo", "--listen", `127.0.0.1:${port}`, "--demo-delay", "0.05"], { cwd: ROOT, stdio: "ignore", detached: true });
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(`http://127.0.0.1:${port}/api/session`)).ok) return demo;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error("the demo did not start");
}

const stop = (demo) => {
  try {
    process.kill(-demo.pid);
  } catch {
    /* already gone */
  }
};

async function pictures(lang) {
  const { chromium } = await import("@playwright/test");
  const port = lang === "de" ? 8093 : 8094;
  const demo = await startDemo(port);
  const browser = await chromium.launch();
  try {
    for (const view of views) {
      const context = await browser.newContext({
        baseURL: `http://127.0.0.1:${port}`, locale: LANGS[lang].locale, viewport: { width: 1280, height: 860 },
        deviceScaleFactor: 1.5, serviceWorkers: "block", reducedMotion: "reduce",
      });
      const page = await context.newPage();
      const marks = await openView(page, view, lang, german);
      await page.waitForTimeout(600);
      await annotate(page, marks);
      await page.screenshot({ path: `${OUT}/${lang}/img/${view.id}.png` });
      await context.close();
      process.stdout.write(`${lang}/${view.id} `);
    }
  } finally {
    await browser.close();
    stop(demo);
  }
}

function page(lang, area) {
  const info = LANGS[lang];
  const parts = [`# ${areas[area][lang]}`, "", `[${info.other === "de" ? "Deutsch" : "English"}](../${info.other}/${area}.md)`, "", info.note, ""];
  if (framing[area]) parts.push(framing[area].lead[lang], "");
  for (const view of views.filter((v) => v.area === area)) {
    parts.push(`## ${view.title[lang]}`, "", view.intro[lang], "", `![${view.title[lang]}](img/${view.id}.png)`, "");
    parts.push(...view.marks.map((mark, i) => `${i + 1}. ${mark[lang]}`), "");
  }
  if (framing[area]) parts.push(framing[area].tail[lang], "");
  return parts.join("\n");
}

await rm(OUT, { recursive: true, force: true });
for (const lang of Object.keys(LANGS)) {
  await mkdir(`${OUT}/${lang}/img`, { recursive: true });
  for (const area of Object.keys(areas)) await writeFile(`${OUT}/${lang}/${area}.md`, page(lang, area));
  if (textOnly) {
    // A transparent pixel so the link check of the site passes without screenshots.
    const pixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==", "base64");
    for (const view of views) await writeFile(`${OUT}/${lang}/img/${view.id}.png`, pixel);
  } else {
    await pictures(lang);
  }
}
console.log(`\nguide written to docs/guide (${views.length} views per language)`);
