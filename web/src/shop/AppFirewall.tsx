import { api, type Job } from "../api";
import { Button, Waits, type ActionResult } from "../elements";
import { useData, useT } from "../lib";

/** What a ufw on the application's host keeps from it, and the one job that opens it. */
export function AppFirewall({ workload, canAct, start }: { workload: string; canAct: boolean; start: (post: () => Promise<Job>) => Promise<ActionResult> }) {
  const t = useT();
  const { data, waiting } = useData<{ closed: string; open: boolean; host: string | null }>(`/api/workloads/${encodeURIComponent(workload)}/firewall`, ["job"]);
  if (!data?.closed || !data.host) return <Waits on={waiting} />;
  const host = data.host;
  return (
    <div className="banner warn" data-testid="app-firewall">
      <p>{data.closed}</p>
      {canAct && data.open && <Button id={`apps/${workload}/firewall`} name={t("Open the firewall for the applications of this host")} effect="change" onPress={() => start(() => api.post<Job>(`/api/hosts/${encodeURIComponent(host)}/app-firewall`))} />}
    </div>
  );
}
