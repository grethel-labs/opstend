import { expect, test } from "@playwright/test";
import { passes } from "../scripts/e2e-passes.mjs";

test("a whole run on a developer's machine measures the speed tests after everything else", () => {
  expect(passes(["--trace", "off"], {})).toEqual([
    { args: ["--trace", "off", "--pass-with-no-tests"], env: { E2E_WITHOUT: "large" } },
    { args: ["--trace", "off", "--pass-with-no-tests", "--project=large"], env: {} },
  ]);
});

test("a chosen project, another browser and CI run as asked", () => {
  for (const [args, env] of [
    [["--project", "desktop"], {}], [["--project=large"], {}], [[], { E2E_PROJECTS: "large" }],
    [[], { E2E_BROWSER: "webkit" }], [[], { CI: "true" }], [["--ui"], {}], [["--list"], {}],
  ] as const) {
    expect(passes([...args], env), JSON.stringify([args, env])).toEqual([{ args: [...args], env: {} }]);
  }
});
