import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Loading } from "../components/Loading";
import { WebAuthority } from "../components/WebAuthority";
import { Button, Choice, Dialog, Field, Link, List, Section, Setting, State, Switch, Text, type ActionResult, useHold, Waits } from "../elements";
import { useCan, useData, useLang, useSession, useT, when, useTn } from "../lib";
import { useSettings } from "./settings/draft";

type HostGrant = { operation: "add" | "edit" | "remove"; target: string };
type AppGrant = { operation: "start" | "stop" | "restart" | "backup" | "configure"; application: string; host?: string; fields?: string[] };
type InstalledApp = { id: string; name: string; environment: string; state: string };
type Token = { only?: string; host_grants?: HostGrant[]; application_grants?: AppGrant[]; id: string; name: string; role: string; kind?: "api" | "ai"; created_by: string; created_at: number; expires: number | null; expired: boolean };
type Certificate = { pem: string; fingerprint: string; names: string[]; address: string; covers: boolean; authority: boolean };
type Made = { token: string; kind: "api" | "ai"; hermes?: boolean; paperclip?: boolean };

/** What Hermes Agent's ~/.hermes/config.yaml needs: OpsTend over MCP and Zorec over A2A.
 * The token stays in ~/.hermes/.env; Hermes fills in ${OPSTEND_TOKEN}. */
export function hermesConfig(origin: string, certificate: boolean): string {
  return [
    "mcp_servers:",
    "  opstend:",
    `    url: "${origin}/mcp"`,
    "    headers:",
    '      Authorization: "Bearer ${OPSTEND_TOKEN}"',
    ...(certificate ? ['    ssl_verify: "${HOME}/.hermes/opstend.crt"'] : []),
    "    timeout: 300",
    "a2a_agents:",
    "  zorec:",
    `    url: "${origin}"`,
    "    auth:",
    "      type: bearer",
    '      token: "${OPSTEND_TOKEN}"',
    "    timeout: 300",
    "    capabilities: [infrastructure, operations]",
  ].join("\n");
}

/** Download and enable the OpsTend plugin for Hermes (its skill), from this version's release. */
export function hermesPlugin(version: string): string {
  const url = `https://github.com/grethel-labs/opstend/releases/download/v${version}/opstend-hermes-plugin.tar.gz`;
  return `mkdir -p ~/.hermes/plugins && curl -fsSL ${url} | tar -xz -C ~/.hermes/plugins && hermes plugins enable opstend`;
}

/** The files and settings Paperclip's process adapter needs for the Zorec connector. */
export function paperclipEnv(origin: string, certificate: boolean): string {
  return [
    `OPSTEND_URL=${origin}`,
    "OPSTEND_TOKEN_FILE=/etc/opstend-paperclip/token",
    ...(certificate ? ["OPSTEND_CA_FILE=/etc/opstend-paperclip/opstend.crt"] : []),
    "OPSTEND_PREPARE=1",
  ].join("\n");
}

/** Download the connector from this version's release. */
export function paperclipConnector(version: string): string {
  const url = `https://github.com/grethel-labs/opstend/releases/download/v${version}/opstend-paperclip-connector.tar.gz`;
  return `sudo mkdir -p /opt/opstend-paperclip && curl -fsSL ${url} | sudo tar -xz -C /opt/opstend-paperclip`;
}

/** Access for programs: API tokens for scripts, and AI access over MCP. */
export function ApiAccess() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Token[]>(isAdmin ? "/api/tokens" : null, []);
  const [name, setName] = useState("");
  const [role, setRole] = useState("operator");
  const [days, setDays] = useState(90);
  const [kind, setKind] = useState<"api" | "ai">("api");
  const [operation, setOperation] = useState<HostGrant["operation"] | "">("");
  const [target, setTarget] = useState("");
  const [appOperation, setAppOperation] = useState<AppGrant["operation"] | "">("");
  const [application, setApplication] = useState("");
  const { data: apps } = useData<InstalledApp[]>(appOperation ? "/api/workloads" : null, []);
  const [fields, setFields] = useState<string[]>([]);
  const [only, setOnly] = useState(false);
  const { data: scopedApp } = useData<{ adapter?: { settings: { name: string; label: string; type: string; template?: string | null }[] } }>(appOperation === "configure" && application ? `/api/workloads/${encodeURIComponent(application)}` : null, [application]);
  const [created, setCreated] = useState<Made | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return <Section id="api" name="API"><Text id="api/only-administrators" name="API" quiet>{t("Only administrators can manage API tokens.")}</Text></Section>;
  if (!data) return <Loading />;
  const roles: Record<string, string> = { viewer: t("Read only"), operator: t("Operate: also run jobs"), admin: t("Administer: also add hosts and change settings") };
  const aiRoles: Record<string, string> = { viewer: t("Look only"), operator: t("Look and prepare changes (you approve them)") };
  const offered = kind === "ai" ? aiRoles : roles;
  const origin = window.location.origin;
  const chooseKind = (next: "api" | "ai") => {
    setKind(next);
    if (next === "ai" && role === "admin") setRole("viewer");
  };

  const grantLabel = (op: HostGrant["operation"]) => ({
    add: t("Add a host"), edit: t("Edit host"), remove: t("Remove host"),
  })[op];

  const appGrantLabel = (op: AppGrant["operation"]) => ({
    start: t("Start"), stop: t("Stop"), restart: t("Restart"), backup: t("Back up now"), configure: t("Change application settings"),
  })[op];

  const grantApplication = role === "operator" && !operation && appOperation;
  // A start page or a bookmark list needs one list and nothing else; an AI program is not it.
  const readsOnly = kind === "api" && role === "viewer";
  const installed = (apps ?? []).filter((x) => x.environment === "production" && ["running", "stopped"].includes(x.state));

  async function create(): Promise<ActionResult> {
    setError(null);
    try {
      const r = await api.post<{ token: string }>("/api/tokens", {
        name: name.trim(), role, days, kind,
        ...(readsOnly && only ? { only: "web-apps" } : {}),
        ...(role !== "viewer" && operation ? { host_grants: [{ operation, target: target.trim() }] } : {}),
        ...(grantApplication ? { application_grants: [{ operation: grantApplication, application, ...(grantApplication === "configure" ? { fields } : {}) }] } : {}),
      });
      setCreated({ token: r.token, kind });
      setName("");
      setTarget("");
      setOperation("");
      setAppOperation("");
      setApplication("");
      setFields([]);
      setOnly(false);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  async function revoke(id: string): Promise<ActionResult> {
    setError(null);
    try {
      await api.del(`/api/tokens/${id}`);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  const missing = (!name.trim() && t("Give it a name."))
    || (role !== "viewer" && operation && !target.trim() && t("Say which host the grant is for."))
    || (grantApplication && !installed.some((x) => x.id === application) && t("Choose an application"))
    || (grantApplication === "configure" && fields.length === 0 && t("Choose at least one setting the token may change."));
  const asked = (id: string) => `api/new-token/${id}`;

  return (
    <>
      <Section id="api/tokens-part" name={t("API tokens")} sub={t("For scripts, automation, `opstend apply` and AI programs. A token never has more rights than the person who created it.")}>
        <List id="api/tokens" name={t("API tokens")} items={data} idOf={(x) => x.id} nameOf={(x) => x.name} empty={t("No API tokens yet.")}>
          {(x) => (
            <>
              <div className="settings-entry">
                <span><b>{x.name}</b> {x.kind === "ai" && <State tone="plain">{t("AI access")}</State>} {x.expired && <State tone="bad">{t("expired")}</State>}</span>
                {x.only === "web-apps" && <span className="small muted">{t("Only the list of web applications")}</span>}
                <span className="small muted">{(x.kind === "ai" ? aiRoles : roles)[x.role] ?? x.role} · {x.created_by} · {x.expires ? t("until {date}", { date: new Date(x.expires * 1000).toLocaleDateString(lang) }) : t("does not expire")} · {when(new Date(x.created_at * 1000).toISOString(), lang)}</span>
                {x.host_grants?.map((grant) => <span className="small muted" key={`${grant.operation}:${grant.target}`}>{grantLabel(grant.operation)} · {grant.target}</span>)}
                {x.application_grants?.map((grant) => <span className="small muted" key={`${grant.operation}:${grant.application}`}>{appGrantLabel(grant.operation)} · {grant.application}{grant.host ? ` · ${grant.host}` : ""}{grant.fields?.length ? ` · ${grant.fields.join(", ")}` : ""}</span>)}
              </div>
              <Button id={`api/tokens/${x.id}/revoke`} name={t("Revoke")} look="danger" small effect="change" by="person" call="DELETE /api/tokens/{}" onPress={() => revoke(x.id)} />
            </>
          )}
        </List>
      </Section>
      <Section id="api/new-token" name={t("New token")}>
        <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); if (!missing) void create(); }}>
          <Field id={asked("name")} name={t("Name")} field="token-name" value={name} onChange={setName} placeholder="backup-script" />
          <Choice id={asked("kind")} name={t("For")} field="token-kind" value={kind} onChange={(v) => chooseKind(v as "api" | "ai")}
            options={[{ value: "api", name: t("Scripts (REST API)") }, { value: "ai", name: t("An AI program (MCP)") }]} />
          <Choice id={asked("role")} name={t("Rights")} field="token-role" value={role} onChange={setRole} options={Object.entries(offered).map(([value, name]) => ({ value, name }))} />
          {readsOnly && <div>
            <Switch id={asked("only")} name={t("Only the list of web applications")} field="token-only" on={only} onChange={setOnly} />
            <Text id={asked("only-what")} name={t("Only the list of web applications")} value={t("For a start page or bookmarks: the token reads that list and nothing else.")}>
              <p className="muted small">{t("For a start page or bookmarks: the token reads that list and nothing else.")}</p>
            </Text>
          </div>}
          <Choice id={asked("days")} name={t("Valid for")} field="token-days" value={String(days)} onChange={(v) => setDays(Number(v))}
            options={[...[7, 90, 365].map((n) => ({ value: String(n), name: tn("{n} day", "{n} days", n, { n }) })), { value: "0", name: t("does not expire") }]} />
          {role !== "viewer" && <Choice id={asked("host-grant")} name={t("Host management grant")} field="host-operation" value={operation} onChange={(v) => setOperation(v as HostGrant["operation"] | "")}
            options={[{ value: "", name: t("None") }, ...(["add", "edit", "remove"] as const).map((op) => ({ value: op, name: grantLabel(op) }))]} />}
          {role !== "viewer" && operation && <Field id={asked("host")} name={operation === "add" ? t("SSH address") : t("Cluster node ID")} field="host-target" value={target} onChange={setTarget} />}
          {role === "operator" && !operation && <Choice id={asked("application-grant")} name={t("Application maintenance grant")} field="application-operation" value={appOperation} onChange={(v) => setAppOperation(v as AppGrant["operation"] | "")}
            options={[{ value: "", name: t("None") }, ...(["start", "stop", "restart", "backup", "configure"] as const).map((op) => ({ value: op, name: appGrantLabel(op) }))]} />}
          {role === "operator" && !operation && appOperation && <Choice id={asked("application")} name={t("Application")} field="application-grant-target" value={application} onChange={(v) => { setApplication(v); setFields([]); }}
            options={[{ value: "", name: t("Choose an application") }, ...installed.map((x) => ({ value: x.id, name: `${x.name} · ${x.id}` }))]} />}
          {grantApplication === "configure" && application && <fieldset className="settings-ticks">
            <legend>{t("Settings this token may change")}</legend>
            {(scopedApp?.adapter?.settings ?? []).filter((setting) => setting.type !== "secret" && !setting.template).map((setting) => (
              <Switch key={setting.name} id={asked(`fields/${setting.name}`)} name={setting.label} on={fields.includes(setting.name)}
                onChange={(on) => setFields(on ? [...fields, setting.name] : fields.filter((field) => field !== setting.name))} />
            ))}
          </fieldset>}
          <div className="settings-more">
            <Button id={asked("create")} name={t("Create token")} look="primary" icon="plus" effect="change" by="person" call="POST /api/tokens" submit disabled={missing || false} onPress={create} />
          </div>
        </form>
        {error && <Text id="api/why" name={t("Why nothing changed")} value={error}><div className="banner warn small" role="alert">{error}</div></Text>}
      </Section>
      <WebAuthority />
      <McpCard origin={origin} />
      <AgentsCard taken={data.map((x) => x.name)} onCreated={(token, system) => { setCreated({ token, kind: "ai", hermes: system === "hermes", paperclip: system === "paperclip" }); reload(); }} />
      <TokenReach />
      <Section id="api/use" name={t("Use the API")}>
        <div className="stack small">
          <Copy value={`curl -H "Authorization: Bearer $OPSTEND_TOKEN" ${origin}/api/hosts`} label="curl" />
          <Copy value={`opstend apply -f cluster.yaml --url ${origin}`} label="opstend apply" />
          <p className="muted"><Link id="api/use/openapi" name={t("Machine-readable description (OpenAPI)")} href="/api/openapi.json" /> · <Link id="api/use/reference" name={t("API reference")} href="https://github.com/grethel-labs/opstend/blob/main/docs/reference/api.md" /></p>
        </div>
      </Section>
      <Dialog id="api/made" name={t("Your new token")} open={created !== null} onClose={() => setCreated(null)} footer={<Button id="api/made/saved" name={t("I saved it")} look="primary" effect="draft" by="person" onPress={() => setCreated(null)} />}>
        <div className="stack" data-testid="new-token" data-zorec-private="">
          <p className="small">{t("Copy it now. It cannot be shown again.")}</p>
          {created && <Copy value={created.token} label={created.kind === "ai" ? t("AI access") : t("API token")} />}
          {created?.hermes && <HermesSteps origin={origin} token={created.token} />}
          {created?.paperclip && <PaperclipSteps origin={origin} token={created.token} />}
          {created?.kind === "ai" && !created.hermes && !created.paperclip && (
            <>
              <p className="small">{t("Give your AI program this address and the token. For Claude Code, one command does it:")}</p>
              <Copy value={`claude mcp add --transport http opstend ${origin}/mcp --header "Authorization: Bearer ${created.token}"`} label="Claude Code" />
              <p className="small">{t("Many other programs take a configuration like this:")}</p>
              <Copy value={JSON.stringify({ mcpServers: { opstend: { type: "http", url: `${origin}/mcp`, headers: { Authorization: `Bearer ${created.token}` } } } })} label="mcpServers" />
            </>
          )}
        </div>
      </Dialog>
    </>
  );
}

/** Whether administrator tokens may also make connection codes and change the automation.
 * Only a person in the web app can change this, so a token never allows itself. */
function TokenReach() {
  const t = useT();
  const { entries, error: listError } = useSettings();
  const { data, reload, error: loadError } = useData<{ connection_codes_and_automation: boolean }>("/api/tokens/settings", []);
  // Drawn only once both answers are there: until then the page is not ready.
  const unread = !(data || loadError) || !(entries || listError);
  useHold(unread);
  const [error, setError] = useState<string | null>(null);
  const entry = entries?.get("api/token-rights");
  const why = loadError || listError;
  if (why) return (
    <Section id="api/rights" name={t("What tokens may do")}>
      <Text id="api/rights/not-loaded" name={t("Problem")} value={why}><div className="banner warn small" role="alert">{why}</div></Text>
    </Section>
  );
  if (!data || !entry) return <Waits on={unread} />;
  const allowed = data.connection_codes_and_automation;
  async function change(): Promise<ActionResult> {
    setError(null);
    try {
      await api.put("/api/tokens/settings", { connection_codes_and_automation: !allowed });
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <Section id="api/rights" name={t("What tokens may do")} sub={t("Connection codes for new nodes and the automation policy are changed in the web app. Allow it for scripts that add nodes or switch automation.")}>
      <Setting id={entry.id} name={entry.name} type="read" value={allowed ? t("Allowed") : t("Not allowed")}>
        <Button id={`${entry.id}/${allowed ? "forbid" : "allow"}`} name={allowed ? t("Do not allow") : t("Allow")} effect="change" by="person" call="PUT /api/tokens/settings" onPress={change} />
      </Setting>
      {error && <Text id="api/rights/why" name={t("Why nothing changed")} value={error}><div className="banner warn small" role="alert">{error}</div></Text>}
    </Section>
  );
}

/** Agent systems such as Hermes Agent: one click makes their access, with least rights. */
function AgentsCard({ taken, onCreated }: { taken: string[]; onCreated: (token: string, system: "hermes" | "paperclip") => void }) {
  const t = useT();
  const [role, setRole] = useState("viewer");
  const [error, setError] = useState<string | null>(null);
  async function connect(system: "hermes" | "paperclip"): Promise<ActionResult> {
    setError(null);
    let name: string = system;
    for (let n = 2; taken.includes(name); n++) name = `${system}-${n}`;
    try {
      const r = await api.post<{ token: string }>("/api/tokens", { name, role, days: 90, kind: "ai" });
      onCreated(r.token, system);
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <Section id="api/agents" name={t("Agent systems: Hermes Agent, Paperclip and others")} sub={t("Zorec works as an infrastructure agent inside other agent systems. They ask it questions or hand it tasks over MCP or A2A; changes become jobs that you approve here.")}>
      <div className="stack small" data-testid="agent-systems">
        <Choice id="api/agents/role" name={t("Rights")} field="agent-role" value={role} onChange={setRole}
          options={[{ value: "viewer", name: t("Look only") }, { value: "operator", name: t("Look and prepare changes (you approve them)") }]} />
        <div className="settings-more">
          <Button id="api/agents/hermes" name={t("Connect Hermes Agent")} look="primary" icon="plus" effect="change" by="person" call="POST /api/tokens" onPress={() => connect("hermes")} />
          <Button id="api/agents/paperclip" name={t("Connect Paperclip")} icon="plus" effect="change" by="person" call="POST /api/tokens" onPress={() => connect("paperclip")} />
        </div>
        <p className="muted">{t("This creates an AI access for 90 days and shows what to paste into Hermes. Other agent systems use the same access: Claude Code, Codex and any program that speaks MCP or A2A.")}</p>
        {error && <Text id="api/agents/why" name={t("Why nothing changed")} value={error}><div className="banner warn small" role="alert">{error}</div></Text>}
      </div>
    </Section>
  );
}

/** The steps in Hermes, with the new access filled in. */
function HermesSteps({ origin, token }: { origin: string; token: string }) {
  const t = useT();
  const { session } = useSession();
  const { data: cert } = useData<Certificate>("/api/web-certificate");
  let shown = 0;
  const step = () => `${++shown}. `;
  return (
    <div className="stack" data-testid="hermes-steps">
      <p className="small">{step()}{t("Put the token into Hermes's secrets file ~/.hermes/.env:")}</p>
      <Copy value={`OPSTEND_TOKEN=${token}`} label="~/.hermes/.env" />
      {cert && (
        <>
          <p className="small">{step()}{t("Save OpsTend's certificate as ~/.hermes/opstend.crt, so that Hermes trusts this address:")}</p>
          <CertificateButton pem={cert.pem} />
        </>
      )}
      <p className="small">{step()}{t("Add this to ~/.hermes/config.yaml:")}</p>
      <Copy value={hermesConfig(origin, !!cert)} label="~/.hermes/config.yaml" block />
      <p className="small">{step()}{t("Install the OpsTend plugin, which teaches Hermes when to ask Zorec and that you approve every change. Then start a new Hermes session.")}</p>
      <Copy value={hermesPlugin(session.version)} label={t("Command")} />
      <p className="small muted">{t("Zorec as an A2A agent also needs Hermes's a2a tools: hermes tools enable a2a --platform cli")}</p>
      {cert && <p className="small muted">{t("Over A2A, Hermes trusts only the certificates of its system: add opstend.crt to them (Debian and Ubuntu: copy it to /usr/local/share/ca-certificates/ and run sudo update-ca-certificates).")}</p>}
    </div>
  );
}

/** The steps for Paperclip, with the new access filled in. */
function PaperclipSteps({ origin, token }: { origin: string; token: string }) {
  const t = useT();
  const { session } = useSession();
  const { data: cert } = useData<Certificate>("/api/web-certificate");
  let shown = 0;
  const step = () => `${++shown}. `;
  return (
    <div className="stack" data-testid="paperclip-steps">
      <p className="small">{step()}{t("On the machine that runs Paperclip, put the token into a file only the Paperclip user can read:")}</p>
      <Copy value={`sudo install -d -m 700 -o paperclip /etc/opstend-paperclip && echo '${token}' | sudo -u paperclip tee /etc/opstend-paperclip/token >/dev/null && sudo chmod 600 /etc/opstend-paperclip/token`} label={t("Command")} />
      {cert && (
        <>
          <p className="small">{step()}{t("Save OpsTend's certificate as /etc/opstend-paperclip/opstend.crt:")}</p>
          <CertificateButton pem={cert.pem} />
        </>
      )}
      <p className="small">{step()}{t("Install the connector:")}</p>
      <Copy value={paperclipConnector(session.version)} label={t("Command")} />
      <p className="small">{step()}{t("Create an agent in Paperclip with the process adapter, command python3 /opt/opstend-paperclip/opstend_paperclip.py, and these settings as its environment:")}</p>
      <Copy value={paperclipEnv(origin, !!cert)} label="env" block />
      <p className="small">{step()}{t("Check the connection and see what Zorec can do with this access:")}</p>
      <Copy value={`sudo -u paperclip env ${paperclipEnv(origin, !!cert).split("\n").filter((l) => !l.startsWith("OPSTEND_PREPARE")).join(" ")} python3 /opt/opstend-paperclip/opstend_paperclip.py check`} label={t("Command")} />
      <p className="small muted">{t("You approve every change in OpsTend. Paperclip only receives the findings and the links.")}</p>
    </div>
  );
}

/** Saves OpsTend's certificate as a file. */
function CertificateButton({ pem, at = "api/made/certificate" }: { pem: string; at?: string }) {
  const t = useT();
  const save = () => {
    const link = Object.assign(document.createElement("a"), { download: "opstend.crt", href: `data:application/x-pem-file;charset=utf-8,${encodeURIComponent(pem)}` });
    link.click();
  };
  return <div className="settings-more"><Button id={at} name={t("Download certificate")} small effect="look" onPress={save} /></div>;
}

/** How AI programs connect, and what they need to trust the connection. */
function McpCard({ origin }: { origin: string }) {
  const t = useT();
  const { data: cert } = useData<Certificate>("/api/web-certificate");
  return (
    <Section id="api/mcp" name={t("AI programs (MCP)")} sub={t("OpsTend speaks the Model Context Protocol, in its current version and the earlier ones. An AI can look and, if you allow it, prepare jobs. It can never approve one and never sees a secret.")}>
      <div className="stack small">
        <Copy value={`${origin}/mcp`} label={t("MCP address")} />
        {cert && (
          <>
            <p>{cert.authority
              ? t("OpsTend's certificate comes from its own authority, so the program must be told to trust that authority. Programs based on Node, such as Claude Code, read it from the variable NODE_EXTRA_CA_CERTS.")
              : t("OpsTend's certificate is self-signed, so the program must be told to trust it. Programs based on Node, such as Claude Code, read it from the variable NODE_EXTRA_CA_CERTS.")}</p>
            <CertificateButton pem={cert.pem} at="api/mcp/certificate" />
            {!cert.covers && (
              <div className="banner warn">
                <div>
                  {t("This certificate does not name the address {address}, so programs will refuse it. On the machine, run this and restart OpsTend:", { address: cert.address })}
                  <Copy value={`sudo opstend web-certificate --renew --address ${cert.address} && sudo systemctl restart opstend`} label={t("Command")} />
                </div>
              </div>
            )}
            <p className="muted">{t("Fingerprint")}: <span className="mono" style={{ wordBreak: "break-all" }}>{cert.fingerprint}</span></p>
          </>
        )}
      </div>
    </Section>
  );
}
