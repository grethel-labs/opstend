import { useState } from "react";
import { api } from "../api";
import { Button, Fact, Facts, FilePick, Section, Text } from "../elements";
import { useLang, useT, useTn, when } from "../lib";
import { Timeline, type Event } from "../look/drawings";
import { parseImport } from "./model";
import type { AppConfig, ConfigExport } from "./types";

export function WhereItLies({ config }: { config: AppConfig }) {
  const t = useT();
  const tn = useTn();
  const secrets = config.blocks.find((b) => b.kind === "secrets")?.items.length ?? 0;
  const state: Record<AppConfig["openbao"]["state"], string> = {
    ready: t("ready"), sealed: t("sealed"), down: t("cannot be reached"), none: t("not set up"),
  };
  const kept = `${tn("{count} secret in OpenBao", "{count} secrets in OpenBao", secrets)} · ${state[config.openbao.state]}`;
  return (
    <Section id="config/where-it-lies" name={t("Where it lies")} data-testid="cfg-where">
      <Facts>
        <Fact id="config/where-it-lies/secrets" name={t("Secrets")} value={kept} />
        {config.openbao.path && <Fact id="config/where-it-lies/path" name={t("Path")} value={config.openbao.path}><code>{config.openbao.path}</code></Fact>}
        <Fact id="config/where-it-lies/settings" name={t("Settings")} value={t("in the state of the fleet, part of every backup of OpsTend.")} />
      </Facts>
      <Text id="config/where-it-lies/reading" name={t("Where it lies")} quiet>{t("The node that runs the application reads them itself. When the application moves, that right moves with it.")}</Text>
    </Section>
  );
}

/** What was changed, newest first, each step on a line with who did it. */
export function History({ config }: { config: AppConfig }) {
  const t = useT();
  const lang = useLang();
  const label = (name: string) => config.blocks.flatMap((b) => b.items).find((i) => i.name === name)?.label ?? name;
  const states = {
    done: { tone: "ok", word: t("Done") }, taken_back: { tone: "warn", word: t("Rolled back") }, failed: { tone: "bad", word: t("Failed") },
  } as const;
  const events: Event[] = config.history.map((h) => ({
    key: h.job ?? `${h.at} ${h.by}`,
    name: [...h.settings.map(label), ...h.secrets.map((s) => t("{name} (a secret)", { name: label(s) }))].join(", "),
    note: h.by,
    when: when(h.at, lang),
    by: "person",
    state: states[h.state],
    to: h.job ? { id: `config/history/${h.job}`, path: `/jobs/${h.job}` } : undefined,
  }));
  return (
    <Section id="config/history" name={t("History")} data-testid="cfg-history">
      {events.length === 0
        ? <Text id="config/history/none" name={t("History")} quiet>{t("Nothing was changed here yet.")}</Text>
        : <Timeline label={t("History")} events={events} />}
    </Section>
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
    <Section id="config/all" name={t("All at once")} sub={t("Settings as a file, to keep or to bring to another installation. Secrets never go into it.")} data-testid="cfg-all">
      <div className="stack">
        <div className="row">
          <Button id="config/all/export" name={t("Export settings")} effect="look" onPress={() => void exportFile()} />
          <FilePick id="config/all/import" name={t("Import")} accept="application/json,.json" onFile={(f) => void importFile(f)} />
        </div>
        {note && <Text id="config/all/note" name={t("All at once")} value={note.text}><div className={`banner small ${note.tone}`}>{note.text}</div></Text>}
      </div>
    </Section>
  );
}
