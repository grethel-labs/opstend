import { useState } from "react";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Dialog, Empty, Loading } from "../components/ui";
import { useCan, useData, useLang, useT, when } from "../lib";

type Token = { id: string; name: string; role: string; created_by: string; created_at: number; expires: number | null; expired: boolean };

/** API tokens for scripts and `opstend apply`. */
export function ApiAccess() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Token[]>(isAdmin ? "/api/tokens" : null, []);
  const [name, setName] = useState("");
  const [role, setRole] = useState("operator");
  const [days, setDays] = useState(90);
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return <Card title="API"><p className="muted">{t("Only administrators can manage API tokens.")}</p></Card>;
  if (!data) return <Loading />;
  const roles: Record<string, string> = { viewer: t("Read only"), operator: t("Operate: also run jobs"), admin: t("Administer: also add hosts and change settings") };
  const origin = window.location.origin;

  async function create() {
    setError(null);
    try {
      const r = await api.post<{ token: string }>("/api/tokens", { name: name.trim(), role, days });
      setCreated(r.token);
      setName("");
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const revoke = (id: string) => api.del(`/api/tokens/${id}`).then(reload, (e) => setError(String(e.message)));

  return (
    <>
      <Card title={t("API tokens")} sub={t("For scripts, automation and `opstend apply`. A token never has more rights than the person who created it.")} flush>
        {data.length === 0 ? <Empty>{t("No API tokens yet.")}</Empty> : data.map((x) => (
          <div key={x.id} className="item"><div className="row between">
            <div style={{ minWidth: 0 }}>
              <b>{x.name}</b> {x.expired && <span className="pill bad plain">{t("expired")}</span>}
              <span className="sub">{roles[x.role] ?? x.role} · {x.created_by} · {x.expires ? t("until {date}", { date: new Date(x.expires * 1000).toLocaleDateString(lang) }) : t("does not expire")} · {when(new Date(x.created_at * 1000).toISOString(), lang)}</span>
            </div>
            <button className="btn small danger" onClick={() => revoke(x.id)}>{t("Revoke")}</button>
          </div></div>
        ))}
      </Card>
      <Card title={t("New token")}>
        <form className="row wrap" onSubmit={(e) => { e.preventDefault(); create(); }}>
          <label className="lbl" style={{ flex: 1, minWidth: 180 }}>{t("Name")}<input className="field" name="token-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="backup-script" /></label>
          <label className="lbl">{t("Rights")}<select className="field" name="token-role" value={role} onChange={(e) => setRole(e.target.value)}>{Object.entries(roles).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
          <label className="lbl">{t("Valid for")}<select className="field" name="token-days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>{t("{n} days", { n: 7 })}</option><option value={90}>{t("{n} days", { n: 90 })}</option><option value={365}>{t("{n} days", { n: 365 })}</option><option value={0}>{t("does not expire")}</option>
          </select></label>
          <button className="btn primary" disabled={!name.trim()}><Icon name="plus" size={14} />{t("Create token")}</button>
        </form>
        {error && <div className="banner warn">{error}</div>}
      </Card>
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
          {created && <Copy value={created} label={t("API token")} />}
        </div>
      </Dialog>
    </>
  );
}
