// What the app reads for one language: the catalog and the fragments over it (#733).
import { readdirSync, readFileSync } from "node:fs";

const locales = new URL("../../src/opstend/locales/", import.meta.url);
const read = (file) => JSON.parse(readFileSync(new URL(file, locales), "utf8"));

/** @param {string} code @returns {Record<string, string>} */
export function catalog(code) {
  const texts = read(`${code}.json`);
  for (const file of readdirSync(new URL("new/", locales)).filter((f) => f.endsWith(".json")).sort()) {
    for (const [english, said] of Object.entries(read(`new/${file}`))) if (code in said) texts[english] = said[code];
  }
  return texts;
}
