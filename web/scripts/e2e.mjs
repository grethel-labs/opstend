import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { passes } from "./e2e-passes.mjs";

const cli = createRequire(import.meta.url).resolve("@playwright/test/cli");
let failed = 0;
for (const { args, env } of passes(process.argv.slice(2), process.env)) {
  const { status, signal } = spawnSync(process.execPath, [cli, "test", ...args], { stdio: "inherit", env: { ...process.env, ...env } });
  if (signal) process.exit(1); // interrupted: the second run does not start
  failed ||= status ?? 1;
}
process.exit(failed);
