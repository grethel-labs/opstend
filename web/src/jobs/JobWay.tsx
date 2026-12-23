// The way of one job as four stations, with who did what when.
import type { AuditEntry, Job } from "../api";
import { useLang, useT, when } from "../lib";
import { Flow, type Thing } from "../look/drawings";
import { behind, useStateWord } from "./way";

export function JobWay({ job: j, events }: { job: Job; events: AuditEntry[] }) {
  const t = useT();
  const lang = useLang();
  const word = useStateWord();
  const at = (...actions: string[]) => events.find((e) => actions.includes(e.action) && e.outcome === "ok")?.at;
  const failed = events.find((e) => ["job.failed", "job.rolled_back"].includes(e.action))?.at;
  const told = (...parts: (string | null | undefined)[]) => parts.filter(Boolean).join(" · ");
  const time = (iso?: string | null) => (iso ? when(iso, lang) : null);
  const approver = j.approved_by === "policy" ? t("by the policy") : j.approved_by;
  const state = word(j.state);
  const here = behind(j.state);
  /** The station the job stands at carries its state; the ones behind it are done. */
  const at_ = (place: number): Thing["state"] => (place < here ? { tone: "ok", word: t("Done") } : place === here && here < 4 ? state : undefined);
  const stations: Thing[] = [
    { key: "proposed", name: t("Proposed"), note: told(j.requested_by, time(j.created_at)), state: at_(0) },
    {
      key: "approved", name: t("Approval"),
      note: told(approver, time(at("job.approve", "job.reject", "job.withdraw")), j.state === "scheduled" ? time(j.not_before) : null),
      state: j.state === "awaiting_approval" ? { tone: "warn", word: t("Waits for you") } : at_(1),
    },
    { key: "run", name: t("Run"), note: told(time(at("job.start")), time(failed)), state: at_(2) },
    { key: "checked", name: t("Checked"), note: told(time(at("job.succeeded"))), state: at_(3) },
  ];
  const label = stations.map((s) => told(s.name, s.note, s.state?.word)).join("; ");
  return <Flow label={label} stages={stations.map((thing) => ({ things: [thing] }))} />;
}
