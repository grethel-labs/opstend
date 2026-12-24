import { useState } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { Button, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { useCan, useData, useT } from "../lib";
import { NetworkSources } from "./NetworkSources";

type Integration = { id: string; type: string; name: string; cluster: string; corosync?: string | null; urls: string[]; source: "ui" | "config"; added_at?: string };

export function Integrations() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Integration[]>("/api/integrations", ["tick", "job"]);
  const [error, setError] = useState<string | null>(null);
  if (!data) return <Loading />;
  async function remove(id: string): Promise<ActionResult> {
    setError(null);
    try {
      await api.del(`/api/integrations/${id}`);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <>
      <Section id="connections" name={t("Connected systems")} sub={t("Tokens are stored encrypted in the cluster. Removing a connection deletes its token and its inventory.")}
        action={isAdmin && <Link id="connections/add" name={t("Add")} to="/infra/add" look="primary" small icon="plus" />}>
        {error && <Text id="connections/why" name={t("Why nothing changed")} value={error}><div className="banner warn small" role="alert">{error}</div></Text>}
        <List id="connections/systems" name={t("Connected systems")} items={data} idOf={(i) => i.id} nameOf={(i) => i.name} empty={t("No connections yet.")}>
          {(i) => (
            <div className="settings-entry">
              <div className="row between">
                <span><b>{i.name}</b> <State tone="plain">{i.corosync ? t("Proxmox cluster") : "Proxmox VE"}</State></span>
                {i.source === "ui" && isAdmin
                  ? <Button id={`connections/systems/${i.id}/remove`} name={t("Remove")} look="danger" small effect="change" by="person" call="DELETE /api/integrations/{}" onPress={() => remove(i.id)} />
                  : <span className="small muted">{t("from the configuration file")}</span>}
              </div>
              <span className="small muted mono">{i.urls.join(" · ")}</span>
            </div>
          )}
        </List>
      </Section>
      <NetworkSources />
    </>
  );
}
