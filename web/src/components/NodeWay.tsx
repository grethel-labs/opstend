import { api, type Job } from "../api";
import { Button, Waits, type ActionResult } from "../elements";
import { useData, useT } from "../lib";

/** Why the leader does not get through to a node in a virtual machine, and the job that helps. */
export function NodeWay({ node, start }: { node: string; start: (post: () => Promise<Job>) => Promise<ActionResult> }) {
  const t = useT();
  const path = `/api/cluster/nodes/${encodeURIComponent(node)}/port`;
  const { data, waiting } = useData<{ text: string; open: boolean }>(path, ["job"]);
  if (!data?.text) return <Waits on={waiting} />;
  return (
    <div className="banner warn" data-testid="node-way">
      <p>{data.text}</p>
      {data.open && <Button id={`cluster/nodes/${node}/port`} name={t("Open the firewall for this node")} effect="change" onPress={() => start(() => api.post<Job>(path))} />}
    </div>
  );
}
