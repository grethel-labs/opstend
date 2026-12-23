// Does A reach B, and where does it stop.
import { useState } from "react";
import { api, type Guest, type Host } from "../../api";
import { Choice, Button, Field, Section, State, type ActionResult } from "../../elements";
import { useData, useRoute, useT } from "../../lib";
import type { NetworkData } from "./types";

type Result = { reachable: boolean; known?: boolean; steps: string[]; hops: string[] };

export function PathCheck({ data }: { data: NetworkData }) {
  const t = useT();
  const { params } = useRoute();
  const { data: guests } = useData<Guest[]>("/api/guests", []);
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [src, setSrc] = useState(params.get("src") ?? "");
  const [dst, setDst] = useState(params.get("dst") ?? "");
  const [port, setPort] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);
  const options = [
    { value: "", name: "–" },
    ...data.clients.filter((c) => c.name).map((c) => ({ value: `client:${c.mac}`, name: `${c.name} (Client)` })),
    ...(guests ?? []).filter((g) => !g.template).map((g) => ({ value: g.id, name: `${g.name} (${g.kind.toUpperCase()})` })),
    ...(hosts ?? []).map((h) => ({ value: h.id, name: `${h.name} (Host)` })),
  ];
  async function check(): Promise<ActionResult> {
    setError(null);
    try {
      setResult(await api.post<Result>("/api/network/explain", { src, dst, port: port ? Number(port) : null }));
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setResult(null);
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <div className="grid cols-2">
      <Section id="network/path" name={t("Does A reach B?")} sub={t("OpsTend follows the path through Wi-Fi, switch ports, VLANs, the gateway firewall and the host bridge.")}>
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void check(); }}>
          <Choice id="network/path/from" name={t("From")} value={src} onChange={setSrc} options={options} />
          <Choice id="network/path/to" name={t("To")} value={dst} onChange={setDst} options={options} />
          <Field id="network/path/port" name={t("Port (optional)")} inputMode="numeric" value={port} share="value" onChange={(v) => setPort(v.replace(/\D/g, ""))} />
          <div><Button id="network/path/check" name={t("Check path")} look="primary" effect="change" by="person" call="POST /api/network/explain" submit
            disabled={(!src || !dst) && t("Choose source and target.")} onPress={check} /></div>
        </form>
      </Section>
      <Section id="network/path/result" name={t("Result")}>
        {error && <div className="banner warn" role="alert">{error}</div>}
        {!result && !error && <p className="muted">{t("Choose source and target.")}</p>}
        {result && (
          <div className="stack">
            {result.known === false
              ? <State tone="plain">{t("cannot be checked")}</State>
              : <State tone={result.reachable ? "ok" : "bad"}>{result.reachable ? t("reachable") : t("not reachable")}</State>}
            <ol className="steps">{result.steps.map((s, i) => <li key={`${i} ${s}`}><span className={`dot ${result.known === false ? "" : result.reachable || i < result.steps.length - 1 ? "done" : "failed"}`}>{i + 1}</span><div>{s}</div></li>)}</ol>
          </div>
        )}
      </Section>
    </div>
  );
}
