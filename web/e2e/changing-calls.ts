// Reads every changing call (POST, PUT, DELETE) out of the source text of the web app.
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

export const SRC = fileURLToPath(new URL("../src", import.meta.url));
const METHODS: Record<string, string> = { post: "POST", put: "PUT", del: "DELETE" };

export function sources(dir = SRC): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? sources(path) : /\.tsx?$/.test(entry.name) ? [path] : [];
  }).sort();
}

/** The end of the text that starts at `from` and is closed by one of `ends` outside brackets and strings. */
function until(text: string, from: number, ends: string): number {
  let depth = 0;
  for (let i = from; i < text.length; i++) {
    const c = text[i];
    if (depth === 0 && ends.includes(c)) return i;
    if (c === '"' || c === "'") {
      for (i++; text[i] !== c; i++) if (text[i] === "\\") i++;
    } else if (c === "`") i = template(text, i);
    else if ("([{".includes(c)) depth++;
    else if (")]}".includes(c)) depth--;
  }
  throw new Error("a call without an end");
}

/** The closing backtick of the template that opens at `from`. */
function template(text: string, from: number): number {
  for (let i = from + 1; i < text.length; i++) {
    if (text[i] === "\\") i++;
    else if (text[i] === "`") return i;
    else if (text[i] === "$" && text[i + 1] === "{") i = until(text, i + 2, "}");
  }
  throw new Error("a template without an end");
}

/** `/api/jobs/${id}/approve` as "/api/jobs/{}/approve"; null when it is no plain path. */
function path(expression: string, source: string): string | null {
  const text = expression.trim();
  if (/^"[^"]*"$/.test(text)) return text.slice(1, -1);
  if (text.startsWith("`") && template(text, 0) === text.length - 1) {
    let out = "";
    for (let i = 1; i < text.length - 1; i++) {
      if (text[i] !== "$" || text[i + 1] !== "{") { out += text[i]; continue; }
      const end = until(text, i + 2, "}");
      const inner = text.slice(i + 2, end);
      out += (out === "" ? named(inner, source) : null) ?? "{}";
      i = end;
    }
    return out.startsWith("/api/") ? out.replace(/(?<!\/)\{\}$/, "{path}") : null;
  }
  return named(text, source);
}

/** A constant of the same file that holds a path: `const base = "/api/…"`. */
function named(name: string, source: string): string | null {
  if (!/^\w+$/.test(name)) return null;
  const found = [...source.matchAll(new RegExp(`const ${name} = (?=["\`])`, "g"))];
  if (found.length !== 1) return null;
  const start = found[0].index + found[0][0].length;
  return path(source.slice(start, until(source, start, ";")), source);
}

/** Every changing call: "POST /api/jobs/{}/approve", or with its file and its words when
 * the path is put together elsewhere: "POST pages/Inference.tsx path". */
export function changingCalls(files = sources()): string[] {
  const calls = new Set<string>();
  for (const file of files) {
    const source = readFileSync(file, "utf8");
    for (const match of source.matchAll(/\bapi\s*\.\s*(post|put|del)\b/g)) {
      let at = match.index + match[0].length;
      if (source[at] === "<") {
        let depth = 0;
        do { if (source[at] === "<") depth++; else if (source[at] === ">" && source[at - 1] !== "=") depth--; at++; } while (depth > 0);
      }
      const method = METHODS[match[1]];
      if (source[at] !== "(") throw new Error(`${relative(SRC, file)}: api.${match[1]} is passed on instead of called, so nobody can tell what it changes`);
      const first = source.slice(at + 1, until(source, at + 1, ",)"));
      calls.add(`${method} ${path(first, source) ?? `${relative(SRC, file)} ${first.trim().replace(/\s+/g, " ")}`}`);
    }
  }
  return [...calls].sort();
}

/** Whether a request may leave the browser for "look" and "draft": GET, or a call of `reads`. */
export function onlyReads(sent: string, reads: string[]): boolean {
  if (sent.startsWith("GET ")) return true;
  return reads.some((call) => new RegExp(`^${call.split("{}").map((part) => part.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&")).join("[^/]+")}$`).test(sent));
}
