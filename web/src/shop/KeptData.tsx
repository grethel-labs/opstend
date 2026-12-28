// The data of removed applications that was kept: where it is, how to get back to it, and how to
// delete it. Shown only when there is some.
import { useState } from "react";
import { api, type Job } from "../api";
import { Button, Dialog, Link, Section, Switch, type ActionResult } from "../elements";
import { size, useCan, useData, useLang, useT, useTn, when } from "../lib";
import { installPath } from "./routes";
import "./shop.css";

export type Kept = {
  id: string; name: string; adapter: string; version: string | null; host_name: string; machine: string;
  since: string | null; backups: number; bytes: number; only_backups: boolean;
};

export function KeptData({ start }: { start: (post: () => Promise<Job>) => Promise<ActionResult> }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const canAct = useCan("operator");
  const { data } = useData<Kept[]>("/api/kept-data", ["job", "workload"]);
  const [asked, setAsked] = useState<Kept | null>(null);
  const [backups, setBackups] = useState(false);
  if (!data?.length) return null;
  const remove = async (): Promise<ActionResult> => {
    if (!asked) return { ok: false, reason: t("That did not work") };
    const result = await start(() => api.post<Job>(`/api/workloads/${encodeURIComponent(asked.id)}/actions`, { action: "remove", purge: true, backups }));
    setAsked(null);
    return result;
  };
  return (
    <Section id="shop-kept" name={t("Kept data")} sub={t("Applications you removed whose data or backups are still there.")} data-testid="kept-data">
      <ul className="kept-list">
        {data.map((k) => (
          <li key={k.id} data-testid={`kept-${k.id}`}>
            <div className="kept-what">
              <b>{k.name}</b>
              <span className="small muted">{[
                k.only_backups && t("Only backups are left"),
                t("On {host}", { host: k.host_name }),
                k.machine && t("in the virtual machine {machine}", { machine: k.machine }),
                k.bytes > 0 && t("{size} at the last backup", { size: size(k.bytes) }),
                k.backups > 0 && tn("{count} backup", "{count} backups", k.backups),
                k.since && t("removed {when}", { when: when(k.since, lang) }),
              ].filter(Boolean).join(" · ")}</span>
            </div>
            {canAct && <div className="row">
              <Link id={`shop-kept/${k.id}/install`} name={k.only_backups ? t("Install again, then restore") : t("Install again")} to={`${installPath(k.adapter)}?kept=${encodeURIComponent(k.id)}`} small look="plain" />
              <Button id={`shop-kept/${k.id}/delete`} name={k.only_backups ? t("Delete backups") : t("Delete data")} small look="danger" effect="change" onPress={async () => { setBackups(k.only_backups); setAsked(k); return { ok: true, waits: "confirmation" }; }} />
            </div>}
          </li>
        ))}
      </ul>
      <Dialog id="shop-kept-delete" open={asked !== null} onClose={() => setAsked(null)} name={asked?.only_backups ? t("Delete the backups of {name}?", { name: asked.name }) : t("Delete the data of {name}?", { name: asked?.name ?? "" })}
        footer={<>
          <Button id="shop-kept-delete/cancel" name={t("Cancel")} effect="look" onPress={() => setAsked(null)} />
          <Button id="shop-kept-delete/yes" name={t("Show what goes")} look="danger" effect="change" by="person" onPress={remove} />
        </>}>
        <p>{asked?.only_backups ? t("Deleted backups cannot be brought back. The next step lists what goes, and nothing happens before you approve it.") : t("Deleted data cannot be brought back. The next step lists what goes, and nothing happens before you approve it.")}</p>
        {asked && !asked.only_backups && asked.backups > 0 && <Switch id="shop-kept-delete/backups" name={t("Delete its backups too")} on={backups} onChange={setBackups} />}
      </Dialog>
    </Section>
  );
}
