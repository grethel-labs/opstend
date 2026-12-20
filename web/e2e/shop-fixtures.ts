// A recorded answer of GET /api/apps/overview, in the shape of the contract (docs/design-app-shop.md).
// Only the tests use it; the server's own demo has its own data.
import type { Instance, Overview, Program, Update, Variant } from "../src/shop/types";

const instance = (over: Partial<Instance>): Instance => ({
  workload: "w", name: "w", variant: null, version: "1.0.0", host_name: "cn-0001", environment: "production", state: "running",
  role: "app", expires_at: null, checks_passed: null, policy: "automatic", update: null, ...over,
});
const update = (over: Partial<Update>): Update => ({
  state: "available", version: "2.0.0", kind: "minor", text: "A newer version is available.", step: null, steps: null,
  scheduled_for: null, job: null, review: null, ...over,
});
const variant = (adapter: string, label: string, over: Partial<Variant> = {}): Variant => ({
  adapter, label, summary: "", order: 100, part: false, version: "1.6.0", status: "curated", devices: [], egress: "none",
  resources: { cpus: 1, memory_mb: 512, storage_gb: 5 }, ...over,
});
const program = (id: string, name: string, over: Partial<Program> = {}): Program => ({
  id, name, description: `${name} does its job.`, category: "Tools", publisher: null, origin: "builtin", repository: null,
  version: "1.0.0", status: "curated", mark: null, system: false, variants: [variant(id, "Standard")], instances: [], waiting: null,
  problems: [], found: null, ...over,
});

export const overview: Overview = {
  checked_at: new Date(Date.now() - 12 * 60_000).toISOString(),
  next_check_at: new Date(Date.now() + 3 * 3600_000).toISOString(),
  looking: false, interval_hours: 6, sources: 3, problems: [], update_default: "autonomous",
  programs: [
    program("inference", "AI gateway", { category: "AI", variants: [variant("inference-gateway", "CPU"), variant("inference-gateway-vulkan", "GPU (Vulkan)", { order: 10 })],
      instances: [instance({ workload: "ai", name: "AI gateway", variant: "inference-gateway-vulkan", version: "1.6.0",
        update: update({ state: "scheduled", version: "1.7.0", text: "Zorec checked it: function and security are fine.", scheduled_for: new Date(Date.now() + 8 * 3600_000).toISOString(), review: "ai:1.7.0" }) })] }),
    program("vaultwarden", "Vaultwarden", { category: "Security", instances: [instance({ workload: "vault", name: "Vaultwarden", version: "1.37.4",
      update: update({ state: "reviewing", version: "1.37.5", step: 3, steps: 6, text: "Function on a copy.", review: "vault:1.37.5" }) })] }),
    program("jellyfin", "Jellyfin", { category: "Media", instances: [instance({ workload: "jelly", name: "Jellyfin", update: update({ version: "1.2.0" }) })] }),
    program("paperless", "Paperless-ngx", { category: "Office", instances: [instance({ workload: "paper", name: "Paperless-ngx",
      update: update({ state: "taken_back", version: "1.0.1", text: "A probe failed; 1.0.0 runs unchanged.", review: "paper:1.0.1" }) })] }),
    program("postgres", "PostgreSQL", { category: "Data", system: true, instances: [instance({ workload: "db", name: "PostgreSQL", role: "system" })] }),
    program("whoami", "Whoami", { category: "Tools", status: "draft", mark: "draft", instances: [instance({ workload: "who", name: "Whoami", environment: "sandbox",
      expires_at: new Date(Date.now() + 3 * 3600_000).toISOString(), checks_passed: true, state: "running" })] }),
    program("speech", "Speech", { category: "AI", version: "0.4.0", variants: [variant("speech-cpu", "CPU", { order: 10 }), variant("speech-gpu", "GPU", { order: 20 }), variant("speech-engine", "Engine only", { order: 30, part: true })] }),
    program("kuma", "Uptime Kuma", { category: "Monitoring", version: "2.0.0", publisher: "grethel-labs" }),
    program("found-svc", "Found service", { category: "Tools", mark: "new", origin: "source", publisher: "grethel-labs", variants: [],
      found: { key: "grethel-labs/found@abc", release: "v0.3.0", file_url: "https://example.invalid/a.yaml", signature: "verified", problems: [] } }),
  ],
};
