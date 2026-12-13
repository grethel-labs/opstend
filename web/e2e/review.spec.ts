import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { createServer } from "node:http";
import { promisify } from "node:util";

const run = promisify(execFile);

test("the review probe blocks writes and does not print page contents", async () => {
  test.skip(test.info().project.name !== "desktop");
  const methods: string[] = [];
  const server = createServer((request, response) => {
    methods.push(request.method!);
    response.setHeader("Content-Type", "text/html");
    response.end(`<h1>Private title</h1><script>
      fetch('/write', { method: 'POST' }).catch(() => {});
    </script>`);
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Missing port");
    const env: NodeJS.ProcessEnv = { ...process.env, OPSTEND_REVIEW_URL: `http://127.0.0.1:${address.port}` };
    for (const key of Object.keys(env)) {
      if (key.startsWith("OPSTEND_REVIEW_") && key !== "OPSTEND_REVIEW_URL") delete env[key];
    }
    const result = await run(process.execPath, ["scripts/review.mjs"], { env }).catch(error => error);
    expect(result.code).toBe(1);
    expect(result.stdout).not.toContain("Private title");
    const data = JSON.parse(result.stdout);
    expect(data.blocked).toBe(2);
    expect(data.pages.map((p: { width: number }) => p.width)).toEqual([1440, 390]);
    expect(methods.length).toBeGreaterThanOrEqual(2);
    expect(new Set(methods)).toEqual(new Set(["GET"]));
  } finally {
    server.close();
  }
});
