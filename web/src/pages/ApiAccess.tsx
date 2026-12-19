import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Dialog, Empty, Loading } from "../components/ui";
import { useCan, useData, useLang, useSession, useT, when, useTn } from "../lib";

type HostGrant = { operation: "add" | "edit" | "remove"; target: string };
type AppGrant = { operation: "start" | "stop" | "restart" | "backup" | "configure"; application: string; host?: string; fields?: string[] };
type InstalledApp = { id: string; name: string; environment: string; state: string };
type Token = { host_grants?: HostGrant[]; application_grants?: AppGrant[]; id: string; name: string; role: string; kind?: "api" | "ai"; created_by: string; created_at: number; expires: number | null; expired: boolean };
type Certificate = { pem: string; fingerprint: string; names: string[]; address: string; covers: boolean };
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
  const { data: scopedApp } = useData<{ adapter?: { settings: { name: string; label: string; type: string; template?: string | null }[] } }>(appOperation === "configure" && application ? `/api/workloads/${encodeURIComponent(application)}` : null, [application]);
  const [created, setCreated] = useState<Made | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return <Card title="API"><p className="muted">{t("Only administrators can manage API tokens.")}</p></Card>;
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
  const installed = (apps ?? []).filter((x) => x.environment === "production" && ["running", "stopped"].includes(x.state));

  async function create() {
    setError(null);
    try {
      const r = await api.post<{ token: string }>("/api/tokens", {
        name: name.trim(), role, days, kind,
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
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const revoke = (id: string) => api.del(`/api/tokens/${id}`).then(reload, (e) => setError(String(e.message)));

  return (
    <>
      <Card title={t("API tokens")} sub={t("For scripts, automation, `opstend apply` and AI programs. A token never has more rights than the person who created it.")} flush>
        {data.length === 0 ? <Empty>{t("No API tokens yet.")}</Empty> : data.map((x) => (
          <div key={x.id} className="item"><div className="row between">
            <div style={{ minWidth: 0 }}>
              <b>{x.name}</b> {x.kind === "ai" && <span className="pill plain">{t("AI access")}</span>} {x.expired && <span className="pill bad plain">{t("expired")}</span>}
              <span className="sub">{(x.kind === "ai" ? aiRoles : roles)[x.role] ?? x.role} · {x.created_by} · {x.expires ? t("until {date}", { date: new Date(x.expires * 1000).toLocaleDateString(lang) }) : t("does not expire")} · {when(new Date(x.created_at * 1000).toISOString(), lang)}</span>
              {x.host_grants?.map((grant) => <span className="sub" key={`${grant.operation}:${grant.target}`}>{grantLabel(grant.operation)} · {grant.target}</span>)}
              {x.application_grants?.map((grant) => <span className="sub" key={`${grant.operation}:${grant.application}`}>{appGrantLabel(grant.operation)} · {grant.application}{grant.host ? ` · ${grant.host}` : ""}{grant.fields?.length ? ` · ${grant.fields.join(", ")}` : ""}</span>)}
            </div>
            <button className="btn small danger" onClick={() => revoke(x.id)}>{t("Revoke")}</button>
          </div></div>
        ))}
      </Card>
      <Card title={t("New token")}>
        <form className="row wrap" onSubmit={(e) => { e.preventDefault(); create(); }}>
          <label className="lbl" style={{ flex: 1, minWidth: 180 }}>{t("Name")}<input className="field" name="token-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="backup-script" /></label>
          <label className="lbl">{t("For")}<select className="field" name="token-kind" value={kind} onChange={(e) => chooseKind(e.target.value as "api" | "ai")}>
            <option value="api">{t("Scripts (REST API)")}</option><option value="ai">{t("An AI program (MCP)")}</option>
          </select></label>
          <label className="lbl">{t("Rights")}<select className="field" name="token-role" value={role} onChange={(e) => setRole(e.target.value)}>{Object.entries(offered).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
          <label className="lbl">{t("Valid for")}<select className="field" name="token-days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>{tn("{n} day", "{n} days", 7, { n: 7 })}</option><option value={90}>{tn("{n} day", "{n} days", 90, { n: 90 })}</option><option value={365}>{tn("{n} day", "{n} days", 365, { n: 365 })}</option><option value={0}>{t("does not expire")}</option>
          </select></label>
          {role !== "viewer" && <div className="row wrap">
            <label className="lbl">{t("Host management grant")}
              <select className="field" name="host-operation" value={operation} onChange={(e) => setOperation(e.target.value as HostGrant["operation"] | "")}>
                <option value="">{t("None")}</option>
                {(["add", "edit", "remove"] as const).map((op) => <option key={op} value={op}>{grantLabel(op)}</option>)}
              </select>
            </label>
            {operation && <label className="lbl">{operation === "add" ? t("SSH address") : t("Cluster node ID")}
              <input className="field" name="host-target" value={target} onChange={(e) => setTarget(e.target.value)} />
            </label>}
          </div>}
          {role === "operator" && !operation && <div className="row wrap">
            <label className="lbl">{t("Application maintenance grant")}
              <select className="field" name="application-operation" value={appOperation} onChange={(e) => setAppOperation(e.target.value as AppGrant["operation"] | "")}>
                <option value="">{t("None")}</option>
                {(["start", "stop", "restart", "backup", "configure"] as const).map((op) => <option key={op} value={op}>{appGrantLabel(op)}</option>)}
              </select>
            </label>
            {appOperation && <label className="lbl">{t("Application")}
              <select className="field" name="application-grant-target" value={application} onChange={(e) => { setApplication(e.target.value); setFields([]); }}>
                <option value="">{t("Choose an application")}</option>
                {installed.map((x) => <option key={x.id} value={x.id}>{x.name} · {x.id}</option>)}
              </select>
            </label>}
            {grantApplication === "configure" && application && <fieldset className="stack">
              <legend>{t("Settings this token may change")}</legend>
              {(scopedApp?.adapter?.settings ?? []).filter((setting) => setting.type !== "secret" && !setting.template).map((setting) => (
                <label key={setting.name} className="chk">
                  <input type="checkbox" checked={fields.includes(setting.name)} onChange={(e) => setFields(e.target.checked ? [...fields, setting.name] : fields.filter((field) => field !== setting.name))} />
                  {setting.label}
                </label>
              ))}
            </fieldset>}
          </div>}
          <button className="btn primary" disabled={!name.trim() || Boolean(role !== "viewer" && operation && !target.trim()) || Boolean(grantApplication && !installed.some((x) => x.id === application)) || (grantApplication === "configure" && fields.length === 0)}><Icon name="plus" size={14} />{t("Create token")}</button>
        </form>
        {error && <div className="banner warn">{error}</div>}
      </Card>
      <McpCard origin={origin} />
      <AgentsCard taken={data.map((x) => x.name)} onCreated={(token, system) => { setCreated({ token, kind: "ai", hermes: system === "hermes", paperclip: system === "paperclip" }); reload(); }} />
      <TokenReach />
      <Card title={t("Use the API")}>
        <div className="stack small">
          <Copy value={`curl -H "Authorization: Bearer $OPSTEND_TOKEN" ${origin}/api/hosts`} label="curl" />
          <Copy value={`opstend apply -f cluster.yaml --url ${origin}`} label="opstend apply" />
          <p className="muted"><a href="/api/openapi.json" target="_blank" rel="noreferrer">{t("Machine-readable description (OpenAPI)")}</a> · <a href="https://github.com/grethel-labs/opstend/blob/main/docs/reference/api.md" target="_blank" rel="noreferrer">{t("API reference")}</a></p>
        </div>
      </Card>
      <Dialog open={created !== null} onClose={() => setCreated(null)} title={t("Your new token")} footer={<button className="btn primary" onClick={() => setCreated(null)}>{t("I saved it")}</button>}>
        <div className="stack" data-testid="new-token">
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
  const { data, reload } = useData<{ connection_codes_and_automation: boolean }>("/api/tokens/settings", []);
  const [error, setError] = useState<string | null>(null);
  if (!data) return null;
  const change = (allowed: boolean) => {
    setError(null);
    api.put("/api/tokens/settings", { connection_codes_and_automation: allowed }).then(reload, (e) => setError(String(e.message)));
  };
  return (
    <Card title={t("What tokens may do")} sub={t("Connection codes for new nodes and the automation policy are changed in the web app. Allow it for scripts that add nodes or switch automation.")}>
      <label className="chk"><input type="checkbox" name="tokens-join-and-automation" checked={data.connection_codes_and_automation} onChange={(e) => change(e.target.checked)} />{t("Administrator tokens may make connection codes and change the automation policy")}</label>
      {error && <div className="banner warn">{error}</div>}
    </Card>
  );
}

/** Agent systems such as Hermes Agent: one click makes their access, with least rights. */
function AgentsCard({ taken, onCreated }: { taken: string[]; onCreated: (token: string, system: "hermes" | "paperclip") => void }) {
  const t = useT();
  const [role, setRole] = useState("viewer");
  const [error, setError] = useState<string | null>(null);
  async function connect(system: "hermes" | "paperclip") {
    setError(null);
    let name: string = system;
    for (let n = 2; taken.includes(name); n++) name = `${system}-${n}`;
    try {
      const r = await api.post<{ token: string }>("/api/tokens", { name, role, days: 90, kind: "ai" });
      onCreated(r.token, system);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Agent systems: Hermes Agent, Paperclip and others")} sub={t("Zorec works as an infrastructure agent inside other agent systems. They ask it questions or hand it tasks over MCP or A2A; changes become jobs that you approve here.")}>
      <div className="stack small" data-testid="agent-systems">
        <div className="row wrap">
          <label className="lbl">{t("Rights")}<select className="field" name="agent-role" value={role} onChange={(e) => setRole(e.target.value)}>
            <option value="viewer">{t("Look only")}</option><option value="operator">{t("Look and prepare changes (you approve them)")}</option>
          </select></label>
          <button className="btn primary" onClick={() => connect("hermes")}><Icon name="plus" size={14} />{t("Connect Hermes Agent")}</button>
          <button className="btn" onClick={() => connect("paperclip")}><Icon name="plus" size={14} />{t("Connect Paperclip")}</button>
        </div>
        <p className="muted">{t("This creates an AI access for 90 days and shows what to paste into Hermes. Other agent systems use the same access: Claude Code, Codex and any program that speaks MCP or A2A.")}</p>
        {error && <div className="banner warn">{error}</div>}
      </div>
    </Card>
  );
}

/** The steps in Hermes, with the new access filled in. */
function HermesSteps({ origin, token }: { origin: string; token: string }) {
  const t = useT();
  const { session } = useSession();
  const { data: cert } = useData<Certificate>("/api/web-certificate");
  const download = cert ? `data:application/x-pem-file;charset=utf-8,${encodeURIComponent(cert.pem)}` : "";
  let shown = 0;
  const step = () => `${++shown}. `;
  return (
    <div className="stack" data-testid="hermes-steps">
      <p className="small">{step()}{t("Put the token into Hermes's secrets file ~/.hermes/.env:")}</p>
      <Copy value={`OPSTEND_TOKEN=${token}`} label="~/.hermes/.env" />
      {cert && (
        <>
          <p className="small">{step()}{t("Save OpsTend's certificate as ~/.hermes/opstend.crt, so that Hermes trusts this address:")}</p>
          <div className="row wrap"><a className="btn small" download="opstend.crt" href={download}>{t("Download certificate")}</a></div>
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
  const download = cert ? `data:application/x-pem-file;charset=utf-8,${encodeURIComponent(cert.pem)}` : "";
  let shown = 0;
  const step = () => `${++shown}. `;
  return (
    <div className="stack" data-testid="paperclip-steps">
      <p className="small">{step()}{t("On the machine that runs Paperclip, put the token into a file only the Paperclip user can read:")}</p>
      <Copy value={`sudo install -d -m 700 -o paperclip /etc/opstend-paperclip && echo '${token}' | sudo -u paperclip tee /etc/opstend-paperclip/token >/dev/null && sudo chmod 600 /etc/opstend-paperclip/token`} label={t("Command")} />
      {cert && (
        <>
          <p className="small">{step()}{t("Save OpsTend's certificate as /etc/opstend-paperclip/opstend.crt:")}</p>
          <div className="row wrap"><a className="btn small" download="opstend.crt" href={download}>{t("Download certificate")}</a></div>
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

/** How AI programs connect, and what they need to trust the connection. */
function McpCard({ origin }: { origin: string }) {
  const t = useT();
  const { data: cert } = useData<Certificate>("/api/web-certificate");
  const download = cert ? `data:application/x-pem-file;charset=utf-8,${encodeURIComponent(cert.pem)}` : "";
  return (
    <Card title={t("AI programs (MCP)")} sub={t("OpsTend speaks the Model Context Protocol, in its current version and the earlier ones. An AI can look and, if you allow it, prepare jobs. It can never approve one and never sees a secret.")}>
      <div className="stack small">
        <Copy value={`${origin}/mcp`} label={t("MCP address")} />
        {cert && (
          <>
            <p>{t("OpsTend's certificate is self-signed, so the program must be told to trust it. Programs based on Node, such as Claude Code, read it from the variable NODE_EXTRA_CA_CERTS.")}</p>
            <div className="row wrap"><a className="btn small" download="opstend.crt" href={download}>{t("Download certificate")}</a></div>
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
    </Card>
  );
}
