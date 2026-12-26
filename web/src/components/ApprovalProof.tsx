// The proof a waiting job asks for with its approval (`asks` of a step, see the server's
// `api.proof`): the approver's own password, a compared CA fingerprint or the key of a
// service. Only a person gives it; once the job is approved, the page forgets it (`forget`).
import { useState } from "react";
import type { Job } from "../api";
import { Field, Switch, Text } from "../elements";
import { useT } from "../lib";
import { ConfirmYourself } from "../pages/Users";

const pairs = (fingerprint: string) => fingerprint.toUpperCase().match(/.{2}/g)?.join(":") ?? fingerprint;

export function useProof(id: string, job: Job | null) {
  const t = useT();
  const [typed, setTyped] = useState({ job: "", password: "", key: "", compared: false });
  const mine = typed.job === job?.id ? typed : { job: job?.id ?? "", password: "", key: "", compared: false };
  const change = (patch: Partial<typeof mine>) => setTyped({ ...mine, ...patch });
  const steps = job?.state === "awaiting_approval" ? job.steps.filter((s) => s.params?.asks) : [];
  const asked = new Map(steps.map((s) => [String(s.params.asks), String(s.params.shown ?? "")]));
  const shown = asked.get("fingerprint");
  const body = {
    ...(mine.password ? { password: mine.password } : {}),
    ...(mine.key ? { key: mine.key } : {}),
    ...(shown && mine.compared ? { compared: shown } : {}),
  };
  const fields = asked.size === 0 ? null : (
    <div className="stack" data-testid="approval-proof">
      {asked.has("password") && <ConfirmYourself id={`${id}/password`} name="approval-password" value={mine.password} onChange={(password) => change({ password })} />}
      {shown && (
        <>
          <Text id={`${id}/fingerprint`} name={t("CA fingerprint")} value={shown}><p className="small">{t("CA fingerprint")}<br /><code className="fingerprint">{pairs(shown)}</code></p></Text>
          <Switch id={`${id}/compared`} name={t("I compared it with one from a source I trust")} by="person" on={mine.compared} onChange={(compared) => change({ compared })} />
        </>
      )}
      {asked.has("key") && <Field id={`${id}/key`} name={t("Key of the service")} type="password" field="service-key" autoComplete="off" value={mine.key} onChange={(key) => change({ key })} />}
    </div>
  );
  const forget = () => setTyped({ job: "", password: "", key: "", compared: false });
  return { body, fields, forget };
}
