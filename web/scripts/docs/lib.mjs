// Shared by the documentation generators: write files, or check that they are current.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, relative } from "node:path";
import { fileURLToPath } from "node:url";

export const ROOT = fileURLToPath(new URL("../../../", import.meta.url));
export const check = process.argv.includes("--check");

const stale = [];

export async function emit(path, content) {
  const full = ROOT + path;
  const text = content.endsWith("\n") ? content : content + "\n";
  if (check) {
    const current = await readFile(full, "utf8").catch(() => null);
    if (current !== text) stale.push(relative(ROOT, full));
    return;
  }
  await mkdir(dirname(full), { recursive: true });
  await writeFile(full, text);
}

export function finish(what, command) {
  if (!check) return console.log(`${what} written`);
  if (!stale.length) return console.log(`${what} up to date`);
  console.error(`${what} out of date. Run \`${command}\` and commit the result:\n  ${stale.join("\n  ")}`);
  process.exit(1);
}
