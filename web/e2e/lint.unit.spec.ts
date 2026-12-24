import { spawnSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const WEB = fileURLToPath(new URL("..", import.meta.url));
/** What the linter says about a new file with this text. */
function lint(text: string) {
  const dir = mkdtempSync(join(WEB, "lint-check-"));
  try {
    writeFileSync(join(dir, "New.tsx"), text);
    const { stdout } = spawnSync("npx", ["oxlint", dir, "-f", "json"], { cwd: WEB, encoding: "utf8" });
    return (JSON.parse(stdout).diagnostics as { code: string }[]).map((d) => d.code);
  } finally {
    rmSync(dir, { recursive: true });
  }
}

test("a new file may not write a control itself or call the pen", () => {
  const forbidden = ["button", "input", "select", "textarea", "a"].map((tag) => lint(`export const New = () => <${tag} />;`));
  for (const codes of forbidden) expect(codes).toContain("react(forbid-elements)");
  for (const from of ["roughjs", "roughjs/bin/rough"])
    expect(lint(`import rough from "${from}";\nexport const pen = rough;`), from).toContain("eslint(no-restricted-imports)");
  expect(lint("export const New = () => <div><b>words</b></div>;")).toEqual([]);
});

/** The files of a folder of the app whose names end like this, with their text. */
function texts(folder: string, end: RegExp) {
  return readdirSync(join(WEB, folder), { recursive: true, encoding: "utf8" }).filter((file) => end.test(file))
    .map((file) => ({ file, text: readFileSync(join(WEB, folder, file), "utf8") }));
}
/** The files in `folder` whose text matches, which no file may. */
const found = (folder: string, end: RegExp, pattern: RegExp, but: (file: string) => boolean = () => false) =>
  texts(folder, end).filter(({ file, text }) => !but(file) && pattern.test(text)).map(({ file }) => `${folder}/${file}`);

test("the attribute of the older search is gone", () => {
  // Left are what only a person sees (private) and the mascot's own drawing (follow, idle).
  const old = /data-zorec(?!-private|-follow|-idle)/;
  const here = (file: string) => file === "lint.unit.spec.ts";
  expect([...found("src", /\.(tsx?|css)$/, old), ...found("e2e", /\.ts$/, old, here), ...found("scripts", /\.mjs$/, old, (file) => file.endsWith("zorec.mjs"))]).toEqual([]);
});

test("only the base components write a control themselves, and only look/ calls the pen", () => {
  // One link is none of the page's own: the one inside release notes that others wrote (AppVersions.tsx).
  const allowed = /\{\/\* oxlint-disable-next-line react\/forbid-elements \*\/\}\n.*\n/g;
  const own = texts("src", /\.tsx$/).filter(({ file }) => !file.startsWith("elements/"));
  expect(own.filter(({ text }) => /<(button|input|select|textarea|a)[\s>]/.test(text.replace(allowed, ""))).map(({ file }) => file)).toEqual([]);
  expect(own.filter(({ text }) => /(oxlint|eslint)-disable.*forbid-elements/.test(text)).map(({ file, text }) => [file, text.match(allowed)?.length])).toEqual([["components/AppVersions.tsx", 1]]);
  expect(found("src", /\.tsx?$/, /from "roughjs|import\("roughjs/, (file) => file.startsWith("look/"))).toEqual([]);
});

test("how long something moves is written in look/motion.css and in Zorec's own figure", () => {
  // His loops are the only ones that have times of their own (design-look.md, section 11).
  const figure = (file: string) => ["look/motion.css", "look/zorec/zorec.css", "components/mascot/mascot.css"].includes(file);
  expect(found("src", /\.(css|tsx)$/, /(animation|transition)[\w-]*"?\s*:[^;{}]*?(?<![\w-])\d*\.?\d+m?s\b/, figure)).toEqual([]);
});

test("only the copy box leaves an element out of the index by saying so", () => {
  const all = readdirSync(join(WEB, "src"), { recursive: true, encoding: "utf8" }).filter((file) => file.endsWith(".tsx"));
  const without = all.filter((file) => /\bid=\{null\}/.test(readFileSync(join(WEB, "src", file), "utf8")));
  expect(without.sort()).toEqual(["components/Copy.tsx"]);
});

// A route that fetches the real answer may still be at it when its test ends; unless the
// routes are removed, the test then fails with "Response has been disposed".
test("a spec that fetches inside a route removes its routes", () => {
  const specs = readdirSync(join(WEB, "e2e"), { recursive: true, encoding: "utf8" }).filter((file) => file.endsWith(".spec.ts"));
  const text = (file: string) => readFileSync(join(WEB, "e2e", file), "utf8");
  const left = specs.filter((file) => /\b(route|r)\.fetch\(/.test(text(file)) && !/afterEach\([\s\S]{0,200}?unrouteAll\(/.test(text(file)));
  expect(left.sort()).toEqual([]);
});
