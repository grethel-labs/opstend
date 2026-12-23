// The result of a panel action in its job: what the service returned, and values it marked
// secret, which can be shown exactly once.
import { useState } from "react";
import { api, type Job } from "../../api";
import { Button, Text } from "../../elements";
import { useT } from "../../lib";
import { Copy } from "../Copy";

export function PanelResult({ job, output }: { job: Job; output: Record<string, unknown> }) {
  const t = useT();
  const [shown, setShown] = useState<Record<string, unknown> | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const secret = Array.isArray(output.secret) ? output.secret.map(String) : [];
  const data = output.data;
  const id = `panel-result/${job.id}`;
  const show = async () => {
    setProblem(null);
    try {
      setShown((await api.get<{ data: Record<string, unknown> }>(`/api/jobs/${encodeURIComponent(job.id)}/panel-result`)).data);
    } catch (e) {
      setProblem(String((e as Error).message));
    }
  };
  return (
    <div className="stack small" data-testid="panel-result">
      {data !== undefined && data !== null && <pre className="cmdout" aria-label={t("Result")}>{typeof data === "string" ? data : JSON.stringify(data, null, 2)}</pre>}
      {secret.length > 0 && job.state === "succeeded" && !shown && (
        <div className="banner">
          <span>{t("The service made values that are shown only once: {keys}. OpsTend keeps no copy.", { keys: secret.join(", ") })}</span>
          <Button id={`${id}/show`} name={t("Show once")} small look="primary" action="reveal" by="person" effect="look" onPress={show} />
        </div>
      )}
      {problem && <Text id={`${id}/problem`} name={problem}><div className="banner warn">{problem}</div></Text>}
      {shown && (
        <div className="stack" data-testid="panel-secret">
          <div className="banner warn">{t("Copy it now: it is not shown again.")}</div>
          {Object.entries(shown).map(([key, value]) => (
            <div key={key}><b>{key}</b><Copy value={typeof value === "string" ? value : JSON.stringify(value)} label={key} /></div>
          ))}
        </div>
      )}
    </div>
  );
}
