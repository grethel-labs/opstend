import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Dialog, Empty, Loading } from "../components/ui";
import { useCan, useData, useLang, useT, when } from "../lib";

type Token = { id: string; name: string; role: string; kind?: "api" | "ai"; created_by: string; created_at: number; expires: number | null; expired: boolean };
type Certificate = { pem: string; fingerprint: string; names: string[]; address: string; covers: boolean };

/** Access for programs: API tokens for scripts, and AI access over MCP. */
export function ApiAccess() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Token[]>(isAdmin ? "/api/tokens" : null, []);
  const [name, setName] = useState("");
  const [role, setRole] = useState("operator");
  const [days, setDays] = useState(90);
  const [kind, setKind] = useState<"api" | "ai">("api");
  const [created, setCreated] = useState<{ token: string; kind: "api" | "ai" } | null>(null);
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

  async function create() {
    setError(null);
    try {
      const r = await api.post<{ token: string }>("/api/tokens", { name: name.trim(), role, days, kind });
      setCreated({ token: r.token, kind });
      setName("");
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
            <option value={7}>{t("{n} days", { n: 7 })}</option><option value={90}>{t("{n} days", { n: 90 })}</option><option value={365}>{t("{n} days", { n: 365 })}</option><option value={0}>{t("does not expire")}</option>
          </select></label>
          <button className="btn primary" disabled={!name.trim()}><Icon name="plus" size={14} />{t("Create token")}</button>
        </form>
        {error && <div className="banner warn">{error}</div>}
      </Card>
      <McpCard origin={origin} />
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
          {created?.kind === "ai" && (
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
