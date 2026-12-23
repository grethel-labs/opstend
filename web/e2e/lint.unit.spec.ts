import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const WEB = fileURLToPath(new URL("..", import.meta.url));
const LIST = ".oxlintrc.not-moved.json";
/** How many files still write their controls themselves. Whoever moves files to the base
 * components takes them off the list and lowers this; it never rises. */
const NOT_MOVED = 39;

const files: string[] = JSON.parse(readFileSync(join(WEB, LIST), "utf8")).overrides[0].files;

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

test("the list of files that have not moved only gets shorter", () => {
  expect(files.length).toBeLessThanOrEqual(NOT_MOVED);
  expect(new Set(files).size).toBe(files.length);
  for (const file of files) {
    expect(file, "one file, no pattern").toMatch(/^src\/[\w/-]+\.tsx$/);
    expect(existsSync(join(WEB, file)), `${file} is gone: take it off ${LIST}`).toBe(true);
    expect(readFileSync(join(WEB, file), "utf8"), `${file} has moved: take it off ${LIST}`).toMatch(/<(button|input|select|textarea|a)[\s>]/);
  }
});

test("only the old components for pages that have not moved leave an element out of the index", () => {
  const all = readdirSync(join(WEB, "src"), { recursive: true, encoding: "utf8" }).filter((file) => file.endsWith(".tsx"));
  const without = all.filter((file) => /\bid=\{null\}/.test(readFileSync(join(WEB, "src", file), "utf8")));
  expect(without.sort()).toEqual(["components/Copy.tsx", "components/ui.tsx"]);
});

// A route that fetches the real answer may still be at it when its test ends; unless the
// routes are removed, the test then fails with "Response has been disposed".
test("a spec that fetches inside a route removes its routes", () => {
  const specs = readdirSync(join(WEB, "e2e"), { recursive: true, encoding: "utf8" }).filter((file) => file.endsWith(".spec.ts"));
  const text = (file: string) => readFileSync(join(WEB, "e2e", file), "utf8");
  const left = specs.filter((file) => /\b(route|r)\.fetch\(/.test(text(file)) && !/afterEach\([\s\S]{0,200}?unrouteAll\(/.test(text(file)));
  expect(left.sort()).toEqual([]);
});
