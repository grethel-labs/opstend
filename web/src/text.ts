import english from "./texts/en.json";

type Id = keyof typeof english;

/** The English text of an id with its placeholders filled in. Choosing the reader's language comes with the pages. */
export function text(id: Id, params: Readonly<Record<string, string>> = {}): string {
  return english[id].replace(/\{(\w+)\}/g, (whole, name: string) => params[name] ?? whole);
}
