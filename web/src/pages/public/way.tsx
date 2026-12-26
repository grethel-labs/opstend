// The way of a request, drawn: from the Internet through the entry to what answers.
import { useT } from "../../lib";
import { Flow, type Thing } from "../../look/drawings";
import { isLayer4, type PublicEntryRow } from "./types";

export function Way({ id, row, external }: { id: string; row: PublicEntryRow; external?: boolean }) {
  const t = useT();
  const s = row.status;
  const layer4 = isLayer4(row);
  const signedIn = !layer4 && row.sign_in?.mode === "required";
  const name = (row.workload_id ? row.workload_name ?? row.workload_id : row.target_name ?? row.workload_name) ?? row.target;
  const path = row.workload_id ? `/apps/${row.workload_id}`
    : row.endpoint?.kind === "guest" ? `/guests/${encodeURIComponent(row.endpoint.guest ?? "")}`
      : row.endpoint?.kind === "host" ? `/hosts/${encodeURIComponent(row.endpoint.host ?? "")}` : null;
  // Only what OpsTend saw is said about the entry; nothing for a proxy it does not run.
  const seen: Thing["state"] = external || !s.checked_at ? undefined
    : s.serving === false ? { tone: "bad", word: t("does not answer") }
      : s.dns_ok === false ? { tone: "bad", word: t("DNS does not point to the entry") }
        : s.serving ? { tone: "ok", word: t("answers") } : undefined;
  const reached: Thing["state"] = external || !s.checked_at || s.target_reached !== false
    ? undefined : { tone: "bad", word: t("cannot be reached") };
  return (
    <Flow label={t("Way of a request: {name} from the Internet through the entry to {target}", { name: row.hostname, target: name })} stages={[
      { things: [{ key: "internet", name: "Internet", note: layer4 ? `${row.hostname}:${row.public_port}` : row.hostname }] },
      {
        by: layer4 ? `${row.protocol?.toUpperCase()} ${row.public_port}` : "HTTPS",
        things: [{ key: "entry", name: external ? t("Your own reverse proxy") : t("Public entry"), state: seen }],
      },
      {
        by: !row.public ? t("limited") : signedIn ? t("sign-in") : t("open to everyone"),
        things: [{ key: "target", name, note: row.target, state: reached, to: path ? { id: `${id}/target`, path } : undefined }],
      },
    ]} />
  );
}
