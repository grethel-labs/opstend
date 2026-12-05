import { api } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading } from "../components/ui";
import { href, useCan, useData, useT } from "../lib";
import { NetworkSources } from "./NetworkSources";

type Integration = { id: string; type: string; name: string; cluster: string; corosync?: string | null; urls: string[]; source: "ui" | "config"; added_at?: string };

export function Integrations() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Integration[]>("/api/integrations", ["tick", "job"]);
  if (!data) return <Loading />;
  return (
    <>
    <Card title={t("Connected systems")} sub={t("Tokens are stored encrypted in the cluster. Removing a connection deletes its token and its inventory.")}
      action={isAdmin && <a className="btn small primary" href={href("/infra/add")}><Icon name="plus" size={14} />{t("Add")}</a>} flush>
      {data.length === 0 && <Empty>{t("No connections yet.")}</Empty>}
      {data.map((i) => (
        <div key={i.id} className="item">
          <div className="row between">
            <b>{i.name} <span className="pill plain">{i.corosync ? t("Proxmox cluster") : "Proxmox VE"}</span></b>
            {i.source === "ui" && isAdmin
              ? <button className="btn small danger" onClick={() => { api.del(`/api/integrations/${i.id}`).then(reload); }}>{t("Remove")}</button>
              : <span className="small muted">{t("from the configuration file")}</span>}
          </div>
          <span className="small muted mono">{i.urls.join(" · ")}</span>
        </div>
      ))}
    </Card>
    <NetworkSources />
    </>
  );
}
