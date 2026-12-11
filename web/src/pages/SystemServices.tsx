import { SystemApprovals } from "../components/SystemApprovals";
import { Card, Loading, Pill } from "../components/ui";
import { href, useData, useT } from "../lib";

type Provider = "builtin" | "managed" | "external" | "none" | "planned";
type Slot = {
  slot: string; title: string; provider: Provider; detail: string; link: string;
  applications: { id: string; name: string; host_name: string | null; state: string; in_use: boolean }[];
};

type Directory = {
  web_url: string | null;
  checks: Record<string, number | null>;
};

function DirectoryDetails({ directory }: { directory: Directory }) {
  const t = useT();
  const labels: Record<string, string> = {
    user_find: t("Users"), group_find: t("Groups"), dnszone_find: t("DNS zones"),
    host_find: t("Hosts"), cert_find: t("Certificates"),
  };
  return <>
    {Object.entries(directory.checks).map(([key, count]) => (
      <span className="chip" key={key}>{labels[key]} · {count ?? t("Unknown")}</span>
    ))}
    {directory.web_url && <a href={directory.web_url} target="_blank" rel="noreferrer">{t("Open FreeIPA")}</a>}
  </>;
}

/** Everything the system itself needs, and what provides it today. */
export function SystemServices() {
  const t = useT();
  const { data } = useData<Slot[]>("/api/system-services");
  const { data: directory } = useData<Directory>("/api/directory");
  if (!data) return <Loading />;
  const words: Record<Provider, string> = {
    builtin: t("Built in"), managed: t("Run by OpsTend"), external: t("External"),
    none: t("Not set up"), planned: t("Not possible yet"),
  };
  // What a person must know about an application next to its name.
  const down: Record<string, string> = { stopped: t("Stopped"), failed: t("Failed"), expired: t("Expired") };
  return (
    <>
    <SystemApprovals />
    <Card title={t("System services")} sub={t("What the system itself needs. Each place is filled by something built in, an application OpsTend runs, or somebody else's service.")} flush>
      <ul className="slots">
        {data.map((s) => (
          <li key={s.slot} className={`slot ${s.provider}`} data-zorec={`slot-${s.slot}`}>
            <div className="row between">
              <b>{s.title}</b>
              <Pill state={s.provider === "planned" || s.provider === "none" ? "unknown" : "system"}>{words[s.provider]}</Pill>
            </div>
            <span className="small muted">{s.detail}</span>
            <span className="row small">
              {s.applications.map((a) => (
                <a key={a.id} className={`chip ${a.in_use ? "role-system" : "unused"}`} href={href(`/apps/${a.id}`)} data-zorec={`slot-app-${a.id}`}>
                  {a.name}{a.host_name ? ` · ${a.host_name}` : ""}{down[a.state] ? ` · ${down[a.state]}` : ""}{a.in_use ? "" : ` · ${t("not in use")}`}
                </a>
              ))}
              {s.slot === "directory" && directory && <DirectoryDetails directory={directory} />}
              {s.link && <a href={href(s.link)}>{s.provider === "none" ? t("Set up") : t("Open")}</a>}
            </span>
          </li>
        ))}
      </ul>
    </Card>
    </>
  );
}
