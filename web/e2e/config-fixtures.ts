// Answers of GET /api/workloads/{id}/config in the shape of the contract (docs/design-app-config.md),
// for the tests until the demo server has its own. The server's demo data is written by its backend.
import type { Job } from "../src/api";
import type { AppsSecrets } from "../src/config/apps";
import type { AppConfig, ConfigItem } from "../src/config/types";

const item = (name: string, label: string, over: Partial<ConfigItem> = {}): ConfigItem => ({
  name, label, help: "", type: "string", options: [], value: null, set: true, required: false, origin: "default",
  editable: true, why_not: null, revealable: false, changed_at: null, targets: [], subscription: null, ...over,
});
const daysAgo = (n: number) => new Date(Date.now() - n * 86400_000).toISOString();

export const config: AppConfig = {
  application: "mqtt-broker",
  adapter_version: "1.2.0",
  openbao: { path: "opstend/apps/mqtt-broker/", state: "ready" },
  secrets_held: 2,
  blocks: [
    { kind: "services", items: [
      item("ai-model", "AI model", { origin: "service", editable: false, value: "AI gateway on cn-0001", help: "A key of its own for this application",
        targets: [{ kind: "env", name: "AI_BASE_URL", service: "broker" }, { kind: "env", name: "AI_API_KEY", service: "broker" }] }),
    ] },
    { kind: "secrets", items: [
      item("admin_password", "Admin password", { type: "secret", origin: "generated", editable: false, revealable: true, changed_at: daysAgo(41),
        why_not: "Made by OpsTend when installing; the data was created with it.", targets: [{ kind: "env", name: "MQTT_ADMIN_PASSWORD", service: "broker" }] }),
      item("database_url", "Database address", { type: "secret", origin: "composed", editable: false, changed_at: daysAgo(41),
        why_not: "Composed from the admin password; it follows when that changes.", targets: [{ kind: "env", name: "DATABASE_URL", service: "broker" }] }),
      item("ntfy_token", "Key for notifications", { type: "secret", origin: "person", set: false, required: true,
        help: "A token of the push service.", targets: [{ kind: "env", name: "NTFY_TOKEN", service: "broker" }] }),
    ] },
    { kind: "subscriptions", items: [
      item("tmdb_key", "Key of the film database", { type: "secret", origin: "subscription", changed_at: daysAgo(5),
        targets: [{ kind: "env", name: "TMDB_API_KEY", service: "broker" }], subscription: { service: "tmdb", field: "api_key", bound_to: "household", found_in: "openbao-household", state: null, note: null } }),
    ] },
    { kind: "settings", items: [
      item("username", "User name", { value: "opstend", origin: "person", changed_at: daysAgo(3), targets: [{ kind: "env", name: "MQTT_USERNAME", service: null }] }),
      item("allow_anonymous", "Allow anonymous clients", { type: "boolean", value: false, help: "Clients without a password may connect.",
        targets: [{ kind: "file", name: "/mosquitto/config/mosquitto.conf", service: "broker" }] }),
      item("log_level", "Log level", { type: "select", options: ["error", "warning", "info", "debug"], value: "info", targets: [{ kind: "env", name: "LOG_LEVEL", service: "broker" }] }),
      item("max_connections", "Most clients at once", { type: "number", value: 100, targets: [{ kind: "action", name: "set-limit", service: "web" }] }),
      item("bridge", "Bridge to another broker", { editable: false, value: null, set: false,
        why_not: "Comes with version 1.3.0 of the adapter; the application runs 1.2.0. Update it first." }),
    ] },
  ],
  needs: [{ name: "ntfy_token", kind: "missing", text: "Key for notifications is required and not set." }],
  history: [
    { at: daysAgo(3), by: "anna", settings: ["username"], secrets: [], job: "job-old-1", state: "done" },
    { at: daysAgo(9), by: "ben", settings: ["log_level"], secrets: ["ntfy_token"], job: "job-old-2", state: "taken_back" },
    { at: daysAgo(20), by: "anna", settings: ["max_connections"], secrets: [], job: null, state: "failed" },
  ],
};

export const exported = { adapter: "mosquitto", adapter_version: "1.2.0", settings: { username: "opstend", allow_anonymous: false, log_level: "info", max_connections: 100 }, left_out: ["admin_password", "database_url", "ntfy_token"] };

export const configJob = (state: string, settings: Record<string, unknown> = { log_level: "debug" }, secrets: Record<string, string> = {}): Job => ({
  id: "job-config-1", title: "Change settings of mqtt-broker", category: "change", target: "workload/mqtt-broker",
  reason: "A backup first.", requested_by: "demo", state, fingerprint: "fp", approved_by: state === "previewed" ? null : "demo",
  created_at: new Date().toISOString(), updated_at: new Date().toISOString(), not_before: null, message: "",
  steps: [{ action: "workload.configure", params: { workload: "mqtt-broker", settings, secrets }, title: "Change the settings on a copy first",
    state: "pending", effect: "", error: null, started_at: null, finished_at: null }],
});

// GET /api/secrets/applications: one application of each state.
export const answer: AppsSecrets = {
  applications: [
    { id: "jellyfin", name: "Jellyfin", settings: 6, secrets: 2, subscriptions: 0, state: "complete", path: "opstend/apps/jellyfin/", needs: [] },
    { id: "paperless", name: "Paperless", settings: 9, secrets: 5, subscriptions: 0, state: "needs_you", path: "opstend/apps/paperless/",
      needs: [{ name: "mail_password", kind: "missing", text: "Password of the mail account is required and not set." }] },
    { id: "mqtt-broker", name: "MQTT Broker", settings: 4, secrets: 3, subscriptions: 2, state: "needs_you", path: "opstend/apps/mqtt-broker/",
      needs: [{ name: "spotify", kind: "unbound", text: "Spotify has no entry for the household." }, { name: "bridge", kind: "newer", text: "A secret of adapter version 1.3.0 waits." }] },
    { id: "ws-tv", name: "Workstation ws-tv", settings: 11, secrets: 3, subscriptions: 4, state: "waits", path: "opstend/apps/ws-tv/", needs: [] },
  ],
};

