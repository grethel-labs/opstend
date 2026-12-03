// Languages and translations for the generated documentation. Every language of the app
// (web/src/languages.json); texts other than English come from translations.json, keyed
// by the English text. A missing translation stops the build.
import { readFileSync } from "node:fs";

export const LANGUAGES = JSON.parse(readFileSync(new URL("../../src/languages.json", import.meta.url), "utf8"));
const TRANSLATED = JSON.parse(readFileSync(new URL("./translations.json", import.meta.url), "utf8"));

/** `text` is an English string or an object with at least `en`. */
export function say(text, lang) {
  const en = typeof text === "string" ? text : text.en;
  if (lang === "en") return en;
  const found = TRANSLATED[en]?.[lang];
  if (found === undefined) throw new Error(`documentation text without a ${lang} translation: ${en.slice(0, 80)}`);
  return found;
}
