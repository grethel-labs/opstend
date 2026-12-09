/** Release notes are Markdown written by others. A small, safe part of it is turned into
 * structure that the Versions card renders as React elements: headings, list items,
 * quotes and GitHub's alerts (`> [!WARNING]`), code spans and links to https addresses.
 * Nothing is ever turned into HTML; everything else stays plain text. Each line keeps the
 * marks the server gave it (workloads/upstream.py). */

export type Mark = "breaking" | "migration" | "security";
export type Line = { text: string; marks: Mark[] };
export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "link"; text: string; href: string; host: string };
export type Alert = "note" | "tip" | "important" | "warning" | "caution";
export type Part = { marks: Mark[]; inline: Inline[] };
export type Block =
  | ({ kind: "heading" } & Part)
  | ({ kind: "text" } & Part)
  | { kind: "blank" }
  | { kind: "list"; items: (Part & { depth: number })[] }
  | { kind: "quote"; alert: Alert | null; lines: Part[] };

/** The address of a link if it may be one: https only, without a user name or password. */
export function safeHref(url: string): string | null {
  try {
    const parsed = new URL(url.trim());
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || !parsed.hostname) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

const TOKEN = /`([^`]{1,500})`|\[([^\]]{1,300})\]\(([^()\s]{1,1000})\)|https:\/\/[^\s<>()[\]`"']{1,1000}/g;
const PUNCTUATION = ".,;:!?";

/** The punctuation at the end of a bare address, which belongs to the sentence. */
function trailing(text: string): string {
  let end = text.length;
  while (end > 0 && PUNCTUATION.includes(text[end - 1])) end--;
  return text.slice(end);
}

/** Code spans and links in a line; everything else is text. */
export function inline(text: string): Inline[] {
  const out: Inline[] = [];
  let at = 0;
  const push = (part: Inline) => {
    const last = out[out.length - 1];
    if (part.kind === "text" && last?.kind === "text") last.text += part.text;
    else if (part.kind !== "text" || part.text) out.push(part);
  };
  for (const match of text.matchAll(TOKEN)) {
    const start = match.index ?? 0;
    let whole = match[0];
    push({ kind: "text", text: text.slice(at, start) });
    if (match[1] !== undefined) {
      push({ kind: "code", text: match[1] });
    } else if (match[2] !== undefined) {
      const href = safeHref(match[3]);
      push(href ? { kind: "link", text: match[2], href, host: new URL(href).host } : { kind: "text", text: whole });
    } else {
      // A bare address ends before the punctuation of its sentence.
      const tail = trailing(whole);
      whole = whole.slice(0, whole.length - tail.length);
      const href = safeHref(whole);
      push(href ? { kind: "link", text: whole, href, host: new URL(href).host } : { kind: "text", text: whole });
      push({ kind: "text", text: tail });
    }
    at = start + match[0].length;
  }
  push({ kind: "text", text: text.slice(at) });
  return out;
}

const ALERTS: Alert[] = ["note", "tip", "important", "warning", "caution"];

function heading(text: string): string | null {
  const trimmed = text.trimStart();
  let level = 0;
  while (level < trimmed.length && trimmed[level] === "#") level++;
  if (level === 0 || level > 6 || (trimmed[level] !== " " && trimmed[level] !== "\t")) return null;
  let rest = trimmed.slice(level).trim();
  while (rest.endsWith("#")) rest = rest.slice(0, -1);
  return rest.trim();
}

/** The lines of a release as blocks, in order. */
export function blocks(lines: Line[]): Block[] {
  const out: Block[] = [];
  for (const { text, marks } of lines) {
    const last = out[out.length - 1];
    const title = heading(text);
    const item = /^(\s*)[-*+]\s+/.exec(text);
    const quote = /^\s{0,3}>\s?/.exec(text);
    if (!text.trim()) {
      if (last && last.kind !== "blank") out.push({ kind: "blank" });
    } else if (title !== null) {
      out.push({ kind: "heading", marks, inline: inline(title) });
    } else if (item) {
      const part = { marks, inline: inline(text.slice(item[0].length)), depth: Math.min(3, Math.floor(item[1].length / 2)) };
      if (last?.kind === "list") last.items.push(part);
      else out.push({ kind: "list", items: [part] });
    } else if (quote) {
      const body = text.slice(quote[0].length);
      const named = /^\[!([A-Za-z]{2,9})\]$/.exec(body.trim());
      const alert = named ? ALERTS.find((a) => a === named[1].toLowerCase()) ?? null : null;
      if (alert) out.push({ kind: "quote", alert, lines: [] });
      else if (last?.kind === "quote") last.lines.push({ marks, inline: inline(body) });
      else out.push({ kind: "quote", alert: null, lines: [{ marks, inline: inline(body) }] });
    } else {
      out.push({ kind: "text", marks, inline: inline(text) });
    }
  }
  while (out[out.length - 1]?.kind === "blank") out.pop();
  return out;
}
