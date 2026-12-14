import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { createServer, type RequestListener } from "node:http";
import { promisify } from "node:util";

const run = promisify(execFile);

async function probe(handler: RequestListener, ...flags: string[]) {
  const server = createServer(handler);
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Missing port");
    const env: NodeJS.ProcessEnv = { ...process.env, OPSTEND_REVIEW_URL: `http://127.0.0.1:${address.port}` };
    for (const key of Object.keys(env)) {
      if (key.startsWith("OPSTEND_REVIEW_") && key !== "OPSTEND_REVIEW_URL") delete env[key];
    }
    const result = await run(process.execPath, ["scripts/review.mjs", ...flags], { env }).catch(error => error);
    expect(result.stdout).not.toContain("Private");
    return { code: result.code ?? 0, data: JSON.parse(result.stdout) };
  } finally {
    server.close();
  }
}

test("the review probe blocks writes and does not print page contents", async () => {
  test.skip(test.info().project.name !== "desktop");
  const methods: string[] = [];
  const { code, data } = await probe((request, response) => {
    methods.push(request.method!);
    response.setHeader("Content-Type", "text/html");
    response.end(`<h1>Private title</h1><script>
      fetch('/write', { method: 'POST' }).catch(() => {});
    </script>`);
  });
  expect(code).toBe(1);
  expect(data.blocked).toBe(2);
  expect(data.pages.map((p: { width: number }) => p.width)).toEqual([1440, 390]);
  expect(methods.length).toBeGreaterThanOrEqual(2);
  expect(new Set(methods)).toEqual(new Set(["GET"]));
});

test("review reports a disconnected local engine and leaves GPU use unverified", async () => {
  test.skip(test.info().project.name !== "desktop");
  const pages: string[] = [];
  const api: Record<string, unknown> = {
    "/api/session": { user: "Private user" },
    "/api/system-services": [{ slot: "ai-model", provider: "managed", applications: [
      { in_use: true, pages: [{ title: "Private panel" }] },
    ] }],
    "/api/zorec/status": { mode: "model", enabled: true, model: "local:Private model" },
    "/api/model-service": {
      active: true, connected: true, gateway: { name: "Private gateway" },
      engines: [{ connected: false, gpu: true, model: "Private model" }],
    },
    "/api/disaster": { ready: false, stale: false },
    "/api/offsite": { applications: [] },
    "/api/disaster/inventory": [{ slot: "ai-model", provider: "managed", problems: [], providers: [] }],
  };
  const { code, data } = await probe((request, response) => {
    if (request.url?.startsWith("/api/")) {
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify(api[request.url]));
      return;
    }
    pages.push(request.url!);
    response.setHeader("Content-Type", "text/html");
    response.end("<section>Private page</section>");
  }, "--opstend");
  expect(pages).toEqual(["/", "/"]);
  expect(code).toBe(1);
  expect(data["model-service"].engines[0]).toMatchObject({
    matchesSelectedLocalModel: true, configuredForGpu: true, connected: false,
  });
  expect(data["model-service"].gap).toBeTruthy();
  expect(data["model-service"].gpuExecution).toBe("unverified");
  expect(data["system-services"].slots[0].panelPages).toBe(1);
  expect(data.pages.every((page: { rendered: boolean }) => page.rendered)).toBe(true);
});
