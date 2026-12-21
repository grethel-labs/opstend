import { useState } from "react";
import { api } from "../api";
import { Card, Pill } from "../components/ui";
import { href, useLang, useT, useTn, when } from "../lib";
import { parseImport } from "./model";
import type { AppConfig, ConfigExport } from "./types";

const HISTORY_STATE = { done: "succeeded", taken_back: "rolled_back", failed: "failed" } as const;

export function WhereItLies({ config }: { config: AppConfig }) {
  const t = useT();
  const tn = useTn();
  const secrets = config.blocks.find((b) => b.kind === "secrets")?.items.length ?? 0;
  const state: Record<AppConfig["openbao"]["state"], string> = {
    ready: t("ready"), sealed: t("sealed"), down: t("cannot be reached"), none: t("not set up"),
  };
  return (
    <Card title={t("Where it lies")}>
      <div className="stack small" data-testid="cfg-where">
        <div><b>{t("Secrets")}</b>: {tn("{count} secret in OpenBao", "{count} secrets in OpenBao", secrets)} · {state[config.openbao.state]}</div>
        {config.openbao.path && <code>{config.openbao.path}</code>}
        <span className="muted">{t("The node that runs the application reads them itself. When the application moves, that right moves with it.")}</span>
        <div><b>{t("Settings")}</b>: {t("in the state of the fleet, part of every backup of OpsTend.")}</div>
      </div>
    </Card>
  );
}

export function History({ config }: { config: AppConfig }) {
  const t = useT();
  const lang = useLang();
  const label = (name: string) => config.blocks.flatMap((b) => b.items).find((i) => i.name === name)?.label ?? name;
  return (
    <Card title={t("History")} flush>
      <div data-testid="cfg-history">
        {config.history.length === 0 ? <div className="empty">{t("Nothing was changed here yet.")}</div> : config.history.map((h, i) => (
          <div key={i} className="item small">
            <div className="row between"><span><b>{h.by}</b> · {when(h.at, lang)}</span><Pill state={HISTORY_STATE[h.state]} /></div>
            <span>{[...h.settings.map(label), ...h.secrets.map((s) => t("{name} (a secret)", { name: label(s) }))].join(", ")}</span>
            {h.job && <a href={href(`/jobs/${h.job}`)}>{t("Open the job")}</a>}
          </div>
        ))}
      </div>
    </Card>
  );
}

/** Export the plain settings as a file; import fills the form and changes nothing until Apply. */
export function AllAtOnce({ workload, adapter, config, onImport }: {
  workload: string; adapter: string; config: AppConfig; onImport: (settings: Record<string, unknown>) => void;
}) {
  const t = useT();
  const [note, setNote] = useState<{ tone: string; text: string } | null>(null);
  async function exportFile() {
    try {
      const file = await api.get<ConfigExport>(`/api/workloads/${encodeURIComponent(workload)}/config/export`);
      const url = URL.createObjectURL(new Blob([JSON.stringify(file, null, 2)], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `${workload}-settings.json`;
      a.click();
      URL.revokeObjectURL(url);
      setNote({ tone: "", text: file.left_out.length ? t("The file holds no secrets. Left out: {names}", { names: file.left_out.join(", ") }) : t("The file holds no secrets.") });
    } catch (e) {
      setNote({ tone: "warn", text: (e as Error).message });
    }
  }
  async function importFile(file: File) {
    const got = parseImport(await file.text(), adapter, config);
    if ("error" in got) {
      setNote({ tone: "warn", text: got.error === "foreign" ? t("This file is from {adapter}, not from this application.", { adapter: got.adapter }) : t("This file is not an export of settings.") });
      return;
    }
    onImport(got.settings);
    const taken = t("Filled into the form; nothing changes until you apply.");
    setNote({ tone: "", text: got.skipped.length ? `${taken} ${t("Not taken from the file: {names}", { names: got.skipped.join(", ") })}` : taken });
  }
  return (
    <Card title={t("All at once")} sub={t("Settings as a file, to keep or to bring to another installation. Secrets never go into it.")}>
      <div className="stack" data-testid="cfg-all">
        <div className="row">
          <button type="button" className="btn" onClick={() => void exportFile()}>{t("Export settings")}</button>
          <label className="btn cfg-file">{t("Import")}
            <input type="file" accept="application/json,.json" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void importFile(f); }} />
          </label>
        </div>
        {note && <div className={`banner small ${note.tone}`}>{note.text}</div>}
      </div>
    </Card>
  );
}
