// Builds the online demo: the web app plus recordings of the demo in every language,
// as static files that any web server (GitHub Pages) can serve.
//
//   node web/scripts/online-demo.mjs <output directory>
//
// Everything is recorded from the demo of exactly this commit, so it never drifts.
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const OUT = resolve(process.argv[2] ?? `${ROOT}site/demo`);

execFileSync("npx", ["vite", "build", "--base=./", `--outDir=${OUT}`, "--emptyOutDir"], {
  cwd: `${ROOT}web`, stdio: "inherit", env: { ...process.env, VITE_ONLINE_DEMO: "1" },
});

// GitHub Pages cannot send headers, so the demo carries its Content-Security-Policy in
// the page. Beyond the app's own policy it allows what the optional model in the browser
// needs: compiling WebAssembly ('wasm-unsafe-eval'), wllama's worker, which it starts
// from a blob: URL, and fetching the pinned model file from Hugging Face, which
// redirects to its CDN under hf.co (us.aws.cdn.hf.co when this was written).
const CSP = [
  "default-src 'self'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "worker-src 'self' blob:",
  "connect-src 'self' https://huggingface.co https://*.hf.co",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "manifest-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");
const page = `${OUT}/index.html`;
writeFileSync(page, readFileSync(page, "utf8").replace(
  '<meta charset="utf-8" />',
  `<meta charset="utf-8" />\n    <meta http-equiv="Content-Security-Policy" content="${CSP}" />`,
));
if (!readFileSync(page, "utf8").includes("Content-Security-Policy")) throw new Error("the policy did not go into index.html");

// The demo's answers in every language, recorded in one process by
// scripts/online_demo.py: nothing listens on a port, so no other program can answer.
execFileSync("uv", ["run", "python", "scripts/online_demo.py", `${OUT}/demo-data`], { cwd: ROOT, stdio: "inherit" });
