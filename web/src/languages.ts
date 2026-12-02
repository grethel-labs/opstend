// The languages of the app. The server has one catalog per language
// (src/opstend/locales/<code>.json, English is the source); a new language needs both.
export const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "de", name: "Deutsch" },
  { code: "fr", name: "Français" },
  { code: "it", name: "Italiano" },
  { code: "es", name: "Español" },
] as const;

export type Lang = (typeof LANGUAGES)[number]["code"];

/** The language to use for a browser language such as "fr-CH"; English otherwise. */
export function pickLang(wanted: string | null | undefined): Lang {
  const code = (wanted ?? "").slice(0, 2).toLowerCase();
  return (LANGUAGES.find((l) => l.code === code)?.code ?? "en") as Lang;
}
