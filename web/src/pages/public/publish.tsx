// Publishing: any port of the fleet from a sheet, or a port of one application on its page.
import { useState } from "react";
import { api, type Job } from "../../api";
import { Loading } from "../../components/Loading";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Choice, Dialog, Field, Link, List, Section, Switch, type ActionResult, useHold, Waits } from "../../elements";
import { useCan, useData, useT } from "../../lib";
import { AccessChoice, asksSignIn, PathsChoice, Preflight, sent, SignInDefault, TargetCheckChoice, withClosed, type Rule, type TargetCheck } from "./choices";
import { PublicEntryLine } from "./line";
import { Warning } from "./words";
import { ADMIN_PORTS, words, type Check, type EntryState, type Kind, type OfApp, type Offered, type Protocol, type PublishPreset, type SignInGroups, type SignInState, type Start, type Targets } from "./types";

/** The sign-in service and its groups. A form appears when it has answered (or failed):
 * what comes late would move the buttons under a person's finger, and a click is lost. */
function useSignIns(asked: boolean) {
  const { data, error } = useData<SignInGroups>(asked ? "/api/publications/sign-in-groups" : null, []);
  return { data, ready: data !== null || error !== null };
}

/** The checks of a name before it is published. */
function useChecks() {
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const check = async (asked: unknown): Promise<ActionResult> => {
    setError(null);
    try {
      setChecks((await api.post<{ checks: Check[] }>("/api/publications/preflight", asked)).checks);
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  };
  return { checks, error, check, forget: () => setChecks(null) };
}

/** On an application's page: its public entries, and adding one. */
export function AppPublicEntries({ workload, canAct, start }: { workload: string; canAct: boolean; start: Start }) {
  const t = useT();
  const { data, waiting } = useData<OfApp>(`/api/workloads/${workload}/publications`);
  if (!data || data.is_entry) return <Waits on={waiting} />;
  if (!data.ports.length && !data.publications.length) return null;
  return (
    <Section id="public/app" name={t("Public entries")} sub={t("Host names under which this application is reachable through the public entry.")} flush>
      {data.provider === "none" && (
        <div className="item small" data-testid="no-entry">
          <span>{t("There is no public entry: this application is reachable in the local network only.")}</span>{" "}
          <Link id="public/app/setup" name={t("Set up public access")} to="/settings?tab=entry" />
        </div>
      )}
      {data.publications.length > 0 && (
        <List id="public/entries" name={t("Public entries")} items={data.publications} idOf={(p) => p.id} nameOf={(p) => p.hostname}>
          {(p) => <PublicEntryLine id={`public/entries/${p.id}`} row={p} external={data.provider === "external"} start={canAct ? start : undefined} />}
        </List>
      )}
      {data.provider !== "none" && data.publications.length === 0 && <div className="item small muted">{t("Not published.")}</div>}
      {data.provider !== "none" && canAct && data.ports.length > 0 && <AddEntry workload={workload} ports={data.ports} managed={data.provider === "managed"} start={start} />}
    </Section>
  );
}

function AddEntry({ workload, ports, managed, start }: { workload: string; ports: Offered[]; managed: boolean; start: Start }) {
  const t = useT();
  const id = "public/add";
  const [open, setOpen] = useState(false);
  const [port, setPort] = useState(0);
  const [hostname, setHostname] = useState(ports[0]?.hostname ?? "");
  const [limited, setLimited] = useState(false);
  const [ranges, setRanges] = useState("");
  const [internal, setInternal] = useState(false);
  const [signIn, setSignIn] = useState<SignInState | null>(null);
  const [rules, setRules] = useState<Rule[]>([]);
  const [pathGroups, setPathGroups] = useState<string[]>([]);
  const { checks, error, check, forget } = useChecks();
  // Asked when the form is opened: a page that only offers it needs no answer yet.
  const signIns = useSignIns(open);
  if (!open) return <div className="item"><div><Button id={id} name={t("Add a public entry")} small effect="look" data-testid="add-entry" onPress={() => setOpen(true)} /></div></div>;
  const chosen = ports[port] ?? ports[0];
  const closed = chosen.closed_paths ?? [];
  const pathRules = withClosed(rules, closed);
  const name = hostname.trim().toLowerCase();
  const certificate = internal ? "internal" : "acme";
  const prepare = () => start(() => api.post<Job>("/api/publications", { workload, service: chosen.service, port: chosen.port, hostname: name, access: limited ? words(ranges) : [], certificate, ...(signIn ? { sign_in: signIn } : {}), ...(pathRules.length ? { paths: sent(pathRules), path_groups: asksSignIn(pathRules) ? pathGroups : [] } : {}) }));
  if (!signIns.ready) return <Loading />;
  return (
    <form className="item stack" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
      {ports.length > 1 && (
        <Choice id={`${id}/port`} name={t("Port")} field="entry-port" value={String(port)} onChange={(v) => { setPort(Number(v)); setRules([]); }}
          options={ports.map((p, i) => ({ value: String(i), name: `${p.service}:${p.port}` }))} />
      )}
      <Field id={`${id}/hostname`} name={t("Host name")} mono field="entry-hostname" placeholder="media.example.org" value={hostname} required
        onChange={(v) => { setHostname(v); forget(); }} help={t("A name of your own domain. Its DNS record must point to the entry before you publish.")} />
      <AccessChoice id={id} field="entry" limited={limited} onLimited={setLimited} ranges={ranges} onRanges={setRanges} rangesExample="192.168.1.0/24, 10.213.0.0/24" />
      {signIns.data && <SignInDefault id={`${id}/sign-in`} known={signIns.data} limited={limited} value={signIn} onChange={setSignIn} field="entry-sign-in" />}
      <PathsChoice id={`${id}/paths`} rules={pathRules} onRules={setRules} groups={pathGroups} onGroups={setPathGroups} closed={closed} askable={managed && (signIn ? signIn.mode === "none" : limited)} field="entry-paths" />
      <Choice id={`${id}/certificate`} name={t("Certificate")} look="list" field="entry-certificate" value={certificate} onChange={(v) => { setInternal(v === "internal"); forget(); }}
        options={[{ value: "acme", name: t("From the entry's certificate authority") },
          { value: "internal", name: t("From Caddy's own authority"), help: t("Caddy's own authority is for names that are not public. Browsers warn until your devices trust its root certificate.") }]} />
      {checks && <Preflight id={`${id}/checks`} checks={checks} testid="preflight" />}
      {error && <Warning id={`${id}/check-problem`} name={t("Check the name")} said={error} alert />}
      <div className="row public-actions">
        <Button id={`${id}/check`} name={t("Check the name")} effect="look" disabled={!name && t("Type a host name first.")} onPress={() => check({ hostname: name, certificate })} />
        <Button id={`${id}/prepare`} name={t("Prepare")} look="primary" effect="change" submit disabled={!name && t("Type a host name first.")} onPress={prepare} />
        <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={() => setOpen(false)} />
      </div>
    </form>
  );
}

/** "Publish a port" on a guest's or host's page: the same form, with the target chosen. The
 * button stands there from the start and says why it cannot be pressed: coming or going with
 * the answer, it would move what stands beside and below it (#1201). */
export function PublishPort({ preset }: { preset: PublishPreset }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const [open, setOpen] = useState(false);
  const { data: state, error, waiting } = useData<EntryState>(canAct ? "/api/public-entry" : null);
  useHold(waiting);
  if (!canAct) return null;
  const reason = state ? state.provider === "none" && t("There is no public entry. Set one up under Settings, Public access.") : error ?? t("Loading …");
  return (
    <>
      <Button id="public/publish-port" name={t("Publish a port")} effect="look" data-testid="publish-port" disabled={reason} onPress={() => setOpen(true)} />
      {open && state && <PublishDialog preset={preset} managed={state.provider === "managed"} onClose={() => setOpen(false)} start={flow.start} />}
      {flow.dialog}
    </>
  );
}

/** Publish any port of the fleet: an application, a virtual machine or container, a host or a private address. */
export function PublishDialog({ preset, managed, onClose, start }: { preset?: PublishPreset; managed: boolean; onClose: () => void; start: Start }) {
  const t = useT();
  const id = "public/publish";
  const { data: targets } = useData<Targets>("/api/publications/targets");
  const signIns = useSignIns(true);
  const signInService = signIns.data;
  const defaultSignIn = !!signInService?.provider;
  const [kind, setKind] = useState<Kind>(preset?.kind ?? "workload");
  const [target, setTarget] = useState(preset?.id ?? "");
  const [service, setService] = useState("");
  const [address, setAddress] = useState("");
  const [via, setVia] = useState("");
  const [port, setPort] = useState("");
  const [protocol, setProtocol] = useState<Protocol>("http");
  const [publicPort, setPublicPort] = useState("");
  const [hostname, setHostname] = useState("");
  const [limited, setLimited] = useState(false);
  const [ranges, setRanges] = useState("");
  const [openChoice, setOpenChoice] = useState(false);
  const [adminChoice, setAdminChoice] = useState(false);
  const [https, setHttps] = useState(false);
  const [targetCheck, setTargetCheck] = useState<TargetCheck>({ check: "verify", authority: "" });
  const [internal, setInternal] = useState(false);
  const [signIn, setSignIn] = useState<SignInState | null>(null);
  const [rules, setRules] = useState<Rule[]>([]);
  const [pathGroups, setPathGroups] = useState<string[]>([]);
  const { checks, error, check, forget } = useChecks();
  const layer4 = protocol !== "http";
  const guarded = !layer4 && (signIn ? signIn.mode === "required" : !limited && defaultSignIn);
  const name = hostname.trim().toLowerCase();
  const number = Number(port);
  const app = targets?.workloads.find((w) => w.id === target);
  const offered = app?.ports.filter((p) => (layer4 ? p.protocol === protocol : p.protocol === "tcp")) ?? [];
  const chosenPort = kind === "workload" ? offered.find((p) => `${p.service}:${p.port}` === service) ?? offered[0] : null;
  const targetPort = kind === "workload" ? chosenPort?.port ?? 0 : number;
  const admin = ADMIN_PORTS.includes(targetPort) && !limited && !guarded;
  const closed = chosenPort?.closed_paths ?? [];
  const pathRules = layer4 ? [] : withClosed(rules, closed);
  const body = () => ({
    kind, hostname: name, port: targetPort, protocol,
    ...(kind === "workload" ? { workload: target, service: chosenPort?.service } : {}),
    ...(kind === "guest" ? { guest: target } : {}),
    ...(kind === "host" ? { host: target } : {}),
    ...(kind === "address" ? { address: address.trim(), ...(via ? { via } : {}) } : {}),
    ...(layer4 ? { public_port: Number(publicPort) || targetPort, open_to_everyone: !limited && openChoice } : { certificate: internal ? "internal" : "acme", upstream_https: https, ...(https && managed ? { upstream_check: targetCheck.check, upstream_authority: targetCheck.check === "verify" ? targetCheck.authority : "" } : {}) }),
    access: limited ? words(ranges) : [],
    admin_port_ok: admin && adminChoice,
    ...(!layer4 && signIn ? { sign_in: signIn } : {}),
    ...(pathRules.length ? { paths: sent(pathRules), path_groups: asksSignIn(pathRules) ? pathGroups : [] } : {}),
  });
  const checkName = () => {
    // With the target once it is chosen: whether the entry reaches it is checked too.
    const { open_to_everyone: _open, admin_port_ok: _admin, sign_in: _sign, paths: _paths, path_groups: _groups, ...chosen } = body() as Record<string, unknown>;
    const named = targetPort > 0 && (kind === "address" ? address.trim() !== "" : target !== "");
    return check(named ? { ...chosen, certificate: internal ? "internal" : "acme" } : { hostname: name, certificate: internal ? "internal" : "acme", protocol });
  };
  const missing = (!name || !targetPort || (kind !== "address" && !target) || (kind === "address" && !address.trim())) && t("Fill in what to publish and the host name first.");
  const unconfirmed = ((layer4 && !limited && !openChoice) || (admin && !adminChoice)) && t("Tick the box above first.");
  const prepare = () => { onClose(); return start(() => api.post<Job>("/api/publications", body())); };
  const choices = kind === "workload" ? targets?.workloads.map((w) => ({ value: w.id, name: w.name }))
    : kind === "guest" ? targets?.guests.map((g) => ({ value: g.id, name: `${g.name} (${g.kind === "vm" ? "VM" : t("container")} ${g.native_id}, ${g.host_name})${g.address ? ` · ${g.address}` : ` · ${t("no address known")}`}` }))
      : kind === "host" ? targets?.hosts.map((h) => ({ value: h.id, name: `${h.name} (${h.address})` })) : [];
  const fixed = !!preset && t("Chosen by the page you come from.");
  return (
    <Dialog id={id} name={t("Publish")} open onClose={onClose}>
      {!targets || !signIns.ready ? <Loading /> : (
        <form className="stack" data-testid="publish-form" onSubmit={(e) => { e.preventDefault(); if (!missing && !unconfirmed) void prepare(); }}>
          <Choice id={`${id}/kind`} name={t("What to publish")} field="publish-kind" value={kind} disabled={fixed} onChange={(v) => { setKind(v as Kind); setTarget(""); setService(""); }}
            options={[{ value: "workload", name: t("An application") }, { value: "guest", name: t("A virtual machine or container") }, { value: "host", name: t("A host") }, { value: "address", name: t("An address in your network") }]} />
          {kind !== "address" ? (
            <Choice id={`${id}/target`} name={t("Target")} field="publish-target" value={target} disabled={fixed} onChange={(v) => { setTarget(v); setService(""); setRules([]); }}
              options={[{ value: "", name: t("Choose"), disabled: true }, ...(choices ?? [])]} />
          ) : (
            <>
              <Field id={`${id}/address`} name={t("Private address")} mono field="publish-address" placeholder="192.168.1.60" value={address} onChange={setAddress} required
                help={t("An address in 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or 100.64.0.0/10.")} />
              <Choice id={`${id}/via`} name={t("Reached by")} field="publish-via" value={via} onChange={setVia}
                options={[{ value: "", name: t("The VPN hub") }, ...targets.nodes.map((n) => ({ value: n.id, name: n.name }))]} />
            </>
          )}
          <Choice id={`${id}/protocol`} name={t("How")} look="list" field="publish-protocol" value={protocol} onChange={(v) => setProtocol(v as Protocol)}
            options={[{ value: "http", name: t("Web page over HTTPS, with a certificate") },
              ...(managed ? [{ value: "tcp", name: t("TCP port, forwarded as it is") }, { value: "udp", name: t("UDP port, forwarded as it is") }] : [])]} />
          {layer4 && <span className="help">{t("A forwarded port has no certificate and nobody signs in in front of it: whoever may open it talks to the target directly.")}</span>}
          {kind === "workload" ? (
            offered.length > 0 ? (
              <Choice id={`${id}/port`} name={t("Port")} field="publish-port" value={chosenPort ? `${chosenPort.service}:${chosenPort.port}` : ""} onChange={setService}
                options={offered.map((p) => ({ value: `${p.service}:${p.port}`, name: `${p.service}:${p.port}` }))} />
            ) : target ? <p className="small muted">{t("This application offers no such port outside.")}</p> : null
          ) : (
            <Field id={`${id}/target-port`} name={t("Port at the target")} type="number" mono field="publish-target-port" min={1} max={65535} value={port} onChange={setPort} required />
          )}
          {layer4 && (
            <Field id={`${id}/public-port`} name={t("Public port of the entry")} type="number" mono field="publish-public-port" min={1} max={65535} placeholder={targetPort ? String(targetPort) : ""}
              value={publicPort} onChange={setPublicPort} help={t("Empty: the same number as at the target. Ports 22, 80, 443, 8443 and the VPN's port are taken.")} />
          )}
          <Field id={`${id}/hostname`} name={t("Host name")} mono field="publish-hostname" placeholder="media.example.org" value={hostname} required onChange={(v) => { setHostname(v); forget(); }}
            help={layer4 ? t("The name people use; its DNS record should point to the entry.") : t("A name of your own domain. Its DNS record must point to the entry before you publish.")} />
          <AccessChoice id={id} field="publish" limited={limited} onLimited={setLimited} ranges={ranges} onRanges={setRanges} rangesExample="198.51.100.0/24, 10.213.0.0/24"
            open={layer4 ? { on: openChoice, set: setOpenChoice } : null} admin={admin ? { on: adminChoice, set: setAdminChoice, port: targetPort } : null} />
          {!layer4 && signInService && <SignInDefault id={`${id}/sign-in`} known={signInService} limited={limited} value={signIn} onChange={setSignIn} field="publish-sign-in" />}
          {!layer4 && <PathsChoice id={`${id}/paths`} rules={pathRules} onRules={setRules} groups={pathGroups} onGroups={setPathGroups} closed={closed} askable={managed && !guarded} field="publish-paths" />}
          {!layer4 && (
            <>
              <Switch id={`${id}/https`} name={t("The target answers over HTTPS itself (such as Proxmox on port 8006)")} field="publish-https" on={https} onChange={setHttps} />
              {https && managed && <TargetCheckChoice id={`${id}/target-check`} value={targetCheck} onChange={setTargetCheck} field="publish-target-check" />}
              <Switch id={`${id}/internal`} name={t("Certificate from Caddy's own authority (for names that are not public)")} field="publish-internal" on={internal} onChange={(on) => { setInternal(on); forget(); }} />
            </>
          )}
          {checks && <Preflight id={`${id}/checks`} checks={checks} testid="publish-preflight" />}
          {error && <Warning id={`${id}/check-problem`} name={t("Check the name")} said={error} alert />}
          <div className="row public-actions">
            <Button id={`${id}/check`} name={t("Check the name")} effect="look" disabled={!name && t("Type a host name first.")} onPress={checkName} />
            <Button id={`${id}/prepare`} name={t("Prepare")} look="primary" effect="change" submit disabled={missing || unconfirmed} onPress={prepare} />
            <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={onClose} />
          </div>
        </form>
      )}
    </Dialog>
  );
}
