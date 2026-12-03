// The languages of the app, listed in languages.json (each in its own name). The server
// has one catalog per language (src/opstend/locales/<code>.json, English is the source);
// tests/test_i18n.py checks that both agree and that every text exists in each.
import list from "./languages.json";

export const LANGUAGES: readonly { code: string; name: string; locale: string }[] = list;

export type Lang = string;

/** The language to use for a browser language such as "fr-CH"; English otherwise. */
export function pickLang(wanted: string | null | undefined): Lang {
  const code = (wanted ?? "").slice(0, 2).toLowerCase();
  return LANGUAGES.find((l) => l.code === code)?.code ?? "en";
}
