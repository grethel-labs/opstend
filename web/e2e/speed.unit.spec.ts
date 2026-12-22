import { expect, test } from "@playwright/test";
import { COARSE, room, strict } from "./speed";

test("the budgets block on a developer's machine, in the nightly run and in a run started by hand", () => {
  for (const env of [{}, { GITHUB_EVENT_NAME: "push" }, ...["schedule", "workflow_dispatch"].map((name) => ({ GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: name }))]) {
    expect(strict(env), JSON.stringify(env)).toBe(true);
    expect(room(env)).toBe(1);
  }
});

test("for pull requests, the merge queue and releases only a collapse blocks", () => {
  for (const name of ["pull_request", "merge_group", "push", undefined]) {
    const env = { GITHUB_ACTIONS: "true", GITHUB_EVENT_NAME: name };
    expect(strict(env), String(name)).toBe(false);
    expect(room(env)).toBe(COARSE);
  }
});
