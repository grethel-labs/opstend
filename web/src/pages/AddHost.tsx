import { useCallback, useEffect, useState } from "react";
import { api, onLive } from "../api";
import { AdoptGuests } from "../components/AdoptGuests";
import { Icon } from "../components/Icon";
import { Card, Loading } from "../components/ui";
import { go, href, useCan, useData, useRoute, useT } from "../lib";
import { Reloader } from "../reload";

type Candidate = { address: string; kind: "linux" | "proxmox" | "unifi" | "opstend-node" | "other"; name: string | null; os: string | null; detail: Record<string, string>; managed: string | null };
type Step = { title: string; state: "pending" | "running" | "done" | "failed" | "skipped"; detail: string };
export type Task = { id: string; kind: string; title: string; state: "running" | "done" | "failed"; steps: Step[]; error: string; result: Record<string, unknown> };
type HubCandidate = { node_id: string; name: string; address: string; score: number; reasons: string[]; usable: boolean };
type Plan = {
  hub: HubCandidate; candidates: HubCandidate[]; vip: string | null; networks: string[]; names: Record<string, string>;
  existing: { hub_node: string; vip: string; endpoint: string; peers: unknown[] } | null;
  found?: { name: string; software: string; host: string }[];
};
type Via = "opstend" | "wireguard" | "connected";
type Where = "lan" | "external" | "command";
type Target = { address: string; kind: "linux" | "proxmox" | "opstend"; name: string | null };

export function useTask(id: string | null) {
  const [task, setTask] = useState<Task | null>(null);
  useEffect(() => {
    setTask(null);
    if (!id) return;
    let alive = true;
    const loader = new Reloader((latest) => api.get<Task>(`/api/onboarding/tasks/${id}`).then((t) => alive && latest() && setTask(t), () => undefined));
    loader.now();
    const timer = window.setInterval(() => loader.change(), 1500);
    const off = onLive((e) => e.type === "onboarding" && e.id === id && loader.change());
    return () => {
      alive = false;
      window.clearInterval(timer);
      off();
      loader.stop();
    };
  }, [id]);
  return task;
}

export function TaskSteps({ task }: { task: Task }) {
  const t = useT();
  return (
    <>
      <ol className="steps" data-testid="task-steps">
        {task.steps.map((s, i) => (
          <li key={i} className={s.state}>
            <span className="dot">{s.state === "done" ? "✓" : s.state === "running" ? <span className="spinner" /> : s.state === "failed" ? "!" : i + 1}</span>
            <div>
              <div>{s.title}</div>
              {s.detail && <div className={`small ${s.state === "failed" ? "warn-text" : "muted"}`}>{s.detail}</div>}
            </div>
          </li>
        ))}
      </ol>
      {task.state === "failed" && <div className="banner warn">{task.error || t("That did not work")}</div>}
    </>
  );
}

const KIND_ICON: Record<string, string> = { proxmox: "server", linux: "terminal", unifi: "network", "opstend-node": "cluster", other: "box" };

export function AddHost() {
  const t = useT();
  const route = useRoute();
  const isAdmin = useCan("admin");
  const whereParam = route.params.get("where");
  const [where, setWhere] = useState<Where | null>(
    whereParam === "lan" || whereParam === "external" || whereParam === "command" ? whereParam : null,
  );
  const hostname = route.params.get("hostname") ?? "";
  const address = route.params.get("address") || hostname;
  const sshUser = route.params.get("user") ?? "root";
  const nodeName = route.params.get("name") ?? "";
  const [target, setTarget] = useState<Target | null>(null);
  const [identity, setIdentity] = useState<{ fingerprint: string; key?: string } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [taskId, setTaskId] = useState<string | null>(null);
  const task = useTask(taskId);

  if (!isAdmin) return <div className="banner warn">{t("Only administrators can add hosts.")}</div>;

  function reset() {
    setTarget(null);
    setIdentity(null);
    setConfirmed(false);
    setTaskId(null);
  }

  const step = taskId ? 3 : confirmed ? 2 : target ? 1 : 0;
  const names = [t("Choose"), t("Confirm identity"), t("Sign in once"), t("Done")];

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/infra")}>{t("Hosts")}</a></div>
          <h1>{t("Add a host")}</h1>
          <p className="muted">{t("OpsTend finds the host, you confirm it is the right one and sign in once. Passwords are used for this setup only and never stored.")}</p>
        </div>
      </div>
      {where !== "command" && (
        <ol className="wizard-steps" aria-label={t("Progress")}>
          {names.map((n, i) => <li key={n} className={i === step ? "current" : i < step ? "past" : ""}>{i + 1}. {n}</li>)}
        </ol>
      )}

      {!where && (
        <div className="preset-grid three">
          <button className="preset" onClick={() => setWhere("lan")} data-zorec="add-lan">
            <span className="row"><Icon name="search" /><b>{t("In my network")}</b></span>
            <span className="small">{t("Search the local network for Proxmox and Linux hosts.")}</span>
          </button>
          <button className="preset" onClick={() => setWhere("external")} data-zorec="add-external">
            <span className="row"><Icon name="link" /><b>{t("External host")}</b></span>
            <span className="small">{t("A server elsewhere, e.g. a VPS or another site. It connects through a VPN that OpsTend finds or sets up.")}</span>
          </button>
          <button className="preset" onClick={() => setWhere("command")} data-zorec="add-command">
            <span className="row"><Icon name="terminal" /><b>{t("Run a command yourself")}</b></span>
            <span className="small">{t("One line to paste on a Linux host in your network. No password needed here.")}</span>
          </button>
        </div>
      )}

      {!where && !taskId && <AdoptGuests onStart={setTaskId} />}
      {where === "command" && <CommandCard onBack={() => setWhere(null)} />}
      {where === "lan" && !target && <Search initialAddress={address} onPick={(c) => setTarget({ ...c, name: c.name || hostname || null })} onBack={() => setWhere(null)} />}
      {where === "external" && !target && <External initialAddress={address} onPick={(c) => setTarget({ ...c, name: c.name || hostname || null })} onBack={() => setWhere(null)} />}

      {target && !confirmed && !taskId && (
        <Identity target={target} identity={identity} onIdentity={setIdentity} onConfirm={() => setConfirmed(true)} onBack={reset} />
      )}
      {target && confirmed && !taskId && identity && (
        target.kind === "opstend"
          ? <ConnectOpsTend target={target} identity={identity} onStart={setTaskId} onBack={reset} />
          : target.kind === "proxmox"
          ? <ProxmoxLogin target={target} identity={identity} onStart={setTaskId} onBack={reset} />
          : <LinuxLogin initialUser={sshUser} initialName={nodeName} target={target} identity={identity} external={where === "external"} onStart={setTaskId} onBack={reset} />
      )}
      {taskId && (
        <Card title={task?.title ?? t("Adding the host")}>
          {task ? <TaskSteps task={task} /> : <Loading />}
          {task?.state === "done" && (
            <div className="row" style={{ marginTop: 12 }}>
              {task.result.host_id ? <button className="btn primary" onClick={() => go(`/hosts/${encodeURIComponent(String(task.result.host_id))}`)}>{t("Open the host")}</button> : null}
              {where === "external" && <a className="btn" href={href("/network/vpn")}>{t("Show the VPN")}</a>}
              <button className="btn" onClick={() => { reset(); setWhere(null); }}>{t("Add another host")}</button>
            </div>
          )}
          {task?.state === "failed" && <div className="row" style={{ marginTop: 12 }}><button className="btn primary" onClick={() => setTaskId(null)}>{t("Try again")}</button><button className="btn" onClick={reset}>{t("Start over")}</button></div>}
        </Card>
      )}
    </>
  );
}

function Search({ initialAddress, onPick, onBack }: { initialAddress: string; onPick: (t: Target) => void; onBack: () => void }) {
  const t = useT();
  const { data: overview } = useData<{ networks: string[] }>("/api/onboarding", []);
  const [networks, setNetworks] = useState("");
  const [taskId, setTaskId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [manual, setManual] = useState(initialAddress);
  const [kind, setKind] = useState<"linux" | "proxmox">("linux");
  const task = useTask(taskId);
  const found = (task?.result.candidates ?? []) as Candidate[];

  const start = useCallback(async (list: string[]) => {
    setError(null);
    try {
      const r = await api.post<Task>("/api/onboarding/scan", { networks: list });
      setTaskId(r.id);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }, []);

  useEffect(() => {
    if (overview && !taskId && !initialAddress) {
      setNetworks(overview.networks.join(", "));
      start(overview.networks);
    }
  }, [overview]); // eslint-disable-line react-hooks/exhaustive-deps

  const label = (c: Candidate) => ({ proxmox: "Proxmox VE", linux: c.os ?? "Linux", unifi: "UniFi", "opstend-node": "OpsTend", other: t("Other system") }[c.kind]);

  return (
    <Card title={t("Hosts in your network")} sub={t("Reads only public greetings in private networks. Nothing is changed.")}
      action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      <form className="row" onSubmit={(e) => { e.preventDefault(); start(networks.split(",").map((s) => s.trim()).filter(Boolean)); }}>
        <label className="lbl" style={{ flex: 1 }}>{t("Networks")}<input className="field" name="networks" value={networks} onChange={(e) => setNetworks(e.target.value)} placeholder="192.168.1.0/24" /></label>
        <button className="btn" disabled={task?.state === "running"}>{task?.state === "running" ? <span className="spinner" /> : <Icon name="refresh" size={14} />}{t("Search again")}</button>
      </form>
      {error && <div className="banner warn">{error}</div>}
      {task?.state === "failed" && <div className="banner warn">{task.error}</div>}
      {(task?.state === "running" || (!task && !initialAddress)) && !error && <p className="muted"><span className="spinner" /> {t("Searching …")}</p>}
      <div className="candidates" data-testid="candidates">
        {found.map((c) => {
          const waiting = c.kind === "opstend-node" && c.detail.state === "fresh";
          const addable = !c.managed && (waiting || c.kind === "linux" || c.kind === "proxmox");
          const source = !c.managed && c.kind === "unifi";
          return (
            <button key={c.address} className="candidate" disabled={!addable && !source} data-zorec={`candidate-${c.address}`}
              onClick={() => source ? go(`/network/sources?type=unifi&url=${encodeURIComponent(`https://${c.address}`)}`) : onPick({ address: c.address, kind: waiting ? "opstend" : c.kind === "proxmox" ? "proxmox" : "linux", name: c.name })}>
              <Icon name={KIND_ICON[c.kind] ?? "box"} size={22} />
              <span className="grow"><b>{c.name ?? c.address}</b><span className="small muted">{c.address} · {waiting ? t("OpsTend, waiting to be connected") : label(c)}</span></span>
              {c.managed ? <span className="pill ok">{t("already added")}</span> : c.kind === "unifi" ? <span className="pill plain">{t("add as a network source")}</span> : c.kind === "opstend-node" && !waiting ? <span className="pill plain">{t("has its own account")}</span> : addable ? <span className="btn small primary" aria-hidden="true"><Icon name="plus" size={14} />{waiting ? t("Connect") : t("Add")}</span> : null}
            </button>
          );
        })}
        {task?.state === "done" && found.length === 0 && <p className="muted">{t("Nothing found. Check the network, or enter the address below.")}</p>}
      </div>
      <details open={initialAddress ? true : undefined}>
        <summary className="small">{t("The host is not listed")}</summary>
        <form className="row" style={{ marginTop: 8 }} onSubmit={(e) => { e.preventDefault(); if (manual.trim()) onPick({ address: manual.trim(), kind, name: null }); }}>
          <label className="lbl" style={{ flex: 1 }}>{t("Address or name")}<input className="field" name="manual-address" value={manual} onChange={(e) => setManual(e.target.value)} /></label>
          <label className="lbl">{t("Kind")}<select className="field" value={kind} onChange={(e) => setKind(e.target.value as "linux" | "proxmox")}><option value="linux">Linux</option><option value="proxmox">Proxmox VE</option></select></label>
          <button className="btn primary" disabled={!manual.trim()}>{t("Next")}</button>
        </form>
      </details>
    </Card>
  );
}

function External({ initialAddress, onPick, onBack }: { initialAddress: string; onPick: (t: Target) => void; onBack: () => void }) {
  const t = useT();
  const [address, setAddress] = useState(initialAddress);
  return (
    <Card title={t("External host")} sub={t("It gets a WireGuard connection to your network first; everything else, including OpsTend itself, goes through that tunnel.")}
      action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      <form className="row" onSubmit={(e) => { e.preventDefault(); if (address.trim()) onPick({ address: address.trim(), kind: "linux", name: null }); }}>
        <label className="lbl" style={{ flex: 1 }}>{t("Public address or name (SSH)")}<input className="field" name="external-address" value={address} onChange={(e) => setAddress(e.target.value)} placeholder="vps.example.com" autoFocus /></label>
        <button className="btn primary" disabled={!address.trim()}>{t("Next")}</button>
      </form>
    </Card>
  );
}

function Identity({ target, identity, onIdentity, onConfirm, onBack }: {
  target: Target; identity: { fingerprint: string; key?: string } | null;
  onIdentity: (i: { fingerprint: string; key?: string }) => void; onConfirm: () => void; onBack: () => void;
}) {
  const t = useT();
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.post<{ fingerprint: string; key?: string }>("/api/onboarding/fingerprint", { kind: target.kind === "linux" ? "ssh" : target.kind, address: target.address })
      .then(onIdentity, (e) => setError(String((e as Error).message)));
  }, [target.address]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <Card title={t("Is this the right host?")} sub={target.name ? `${target.name} · ${target.address}` : target.address}
      action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      {error && <div className="banner warn">{error}</div>}
      {!identity && !error && <p className="muted"><span className="spinner" /> {t("Reading the identity …")}</p>}
      {identity && (
        <div className="stack">
          <code className="fingerprint" data-testid="fingerprint">{identity.fingerprint}</code>
          <p className="small muted">
            {target.kind === "opstend"
              ? t("Compare it on the new machine: sudo openssl x509 -in /etc/opstend/tls.crt -noout -fingerprint -sha256")
              : target.kind === "proxmox"
              ? t("Compare it with the host: Proxmox web interface → node → System → Certificates (pveproxy-ssl.pem or pve-ssl.pem).")
              : t("Compare it on the host if you can: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub")}
          </p>
          <div className="row"><button className="btn primary" onClick={onConfirm}><Icon name="check" size={14} />{t("Yes, this is my host")}</button></div>
        </div>
      )}
    </Card>
  );
}

function LinuxLogin({ target, identity, external, initialUser, initialName, onStart, onBack }: {
  target: Target; identity: { fingerprint: string; key?: string }; external: boolean; initialUser: string; initialName: string; onStart: (id: string) => void; onBack: () => void;
}) {
  const t = useT();
  const [user, setUser] = useState(initialUser);
  const [name, setName] = useState(initialName);
  const [auth, setAuth] = useState<"password" | "key">("password");
  const [secret, setSecret] = useState("");
  const [direction, setDirection] = useState("auto");
  const [endpoint, setEndpoint] = useState("");
  const [hub, setHub] = useState("");
  const [vip, setVip] = useState("");
  const [access, setAccess] = useState<"cluster" | "network">("cluster");
  const [trust, setTrust] = useState<"managed" | "member">("managed");
  const [via, setVia] = useState<Via>("opstend");
  const [wgConfig, setWgConfig] = useState("");
  const [vpnAddress, setVpnAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const { data: plan, error: planError } = useData<Plan>(external ? "/api/onboarding/vpn-plan" : null, []);

  function loginBody(): Record<string, unknown> {
    return {
      address: target.address, host_key: identity.key, user,
      [auth === "password" ? "password" : "private_key"]: secret,
    };
  }

  async function suggestName() {
    setError(null);
    try {
      const suggestion = await api.post<{ name: string }>("/api/onboarding/linux/name", loginBody());
      setName(suggestion.name);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }

  async function submit() {
    setError(null);
    try {
      const body = { ...loginBody(), name: name.trim(), external, ...(external ? { trust } : {}) };
      if (external && via === "opstend") {
        Object.assign(body, { direction, endpoint: endpoint || null, hub_node: hub || null, vip: vip || null, access });
      } else if (external) {
        Object.assign(body, { vpn: via, wireguard_config: via === "wireguard" ? wgConfig : null, vpn_address: via === "connected" ? vpnAddress.trim() || null : null });
      }
      const task = await api.post<Task>("/api/onboarding/linux", body);
      setSecret("");
      setWgConfig("");
      onStart(task.id);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }

  const chosen = plan?.candidates.find((c) => c.node_id === (hub || plan.hub.node_id));

  return (
    <div className={external ? "halves" : "grid"}>
      <Card title={t("Sign in once")} sub={t("Root, or a user with sudo. Used for this setup only.")} action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
        <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <label className="lbl">{t("User name")}<input className="field" name="ssh-user" value={user} onChange={(e) => setUser(e.target.value)} autoComplete="off" /></label>
          <label className="lbl">{t("OpsTend node name")}<input className="field" name="opstend-node-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={39} pattern={"[A-Za-z0-9][A-Za-z0-9\\-]*"} placeholder={t("Use the host name")} /></label>
          <div className="seg" role="group" aria-label={t("Sign-in method")}>
            <button type="button" aria-pressed={auth === "password"} onClick={() => setAuth("password")}>{t("Password")}</button>
            <button type="button" aria-pressed={auth === "key"} onClick={() => setAuth("key")}>{t("Private key")}</button>
          </div>
          {auth === "password"
            ? <label className="lbl">{t("Password")}<input className="field" type="password" name="ssh-password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" /></label>
            : <label className="lbl">{t("Private key (unencrypted, for this setup only)")}<textarea className="field" data-zorec-private rows={5} value={secret} onChange={(e) => setSecret(e.target.value)} /></label>}
          {error && <div className="banner warn">{error}</div>}
          <div className="row">
            <button type="button" className="btn" disabled={!secret || !user} onClick={suggestName}>{t("Suggest a node name")}</button>
            <button className="btn primary" disabled={!secret || !user || (external && via === "wireguard" && !wgConfig.trim())} data-zorec="add-start"><Icon name="plus" size={14} />{t("Add the host")}</button></div>
        </form>
      </Card>
      {external && (
        <Card title={t("VPN")} sub={t("How the new host reaches your network")}>
          <fieldset className="choices" style={{ marginBottom: 12 }} data-zorec="host-trust">
            <legend className="small"><b>{t("How far do you trust this machine?")}</b></legend>
            <label className="choice"><input type="radio" name="host-trust" value="managed" checked={trust === "managed"} onChange={() => setTrust("managed")} />
              <span><b>{t("Managed (recommended)")}</b><span className="small muted">{t("It gets the same updates, backups and applications, but only carries out. A break-in there cannot decide anything about your other machines.")}</span></span></label>
            <label className="choice"><input type="radio" name="host-trust" value="member" checked={trust === "member"} onChange={() => setTrust("member")} />
              <span><b>{t("Fully trusted")}</b><span className="small muted">{t("It may become a controller and take over applications when another host fails, e.g. in a cluster of rented servers. Whoever takes it over controls the whole fleet.")}</span></span></label>
          </fieldset>
          <fieldset className="choices" style={{ marginBottom: 12 }}>
            <legend className="sr-only">{t("How the new host reaches your network")}</legend>
            {([["opstend", t("OpsTend's VPN"), t("Recommended: WireGuard, set up and kept running by OpsTend.")],
              ["wireguard", t("My own WireGuard server"), t("For example wg-easy, OPNsense or a Fritz!Box: paste the client configuration it made for this host.")],
              ["connected", t("It is already connected"), t("Any VPN already on the host, such as NetBird, Tailscale or OpenVPN.")]] as const).map(([id, title, text]) => (
              <label key={id} className="choice"><input type="radio" name="vpn-via" value={id} checked={via === id} onChange={() => setVia(id)} />
                <span><b>{title}</b><span className="small muted">{text}</span></span></label>
            ))}
          </fieldset>
          {plan?.found && plan.found.length > 0 && (
            <p className="small banner" data-testid="vpn-found">
              {t("Found in your network: {list}. To use it, choose your own WireGuard server or “already connected”.", { list: plan.found.map((f) => `${f.name} (${f.host})`).join(", ") })}
            </p>
          )}
          {via === "wireguard" && (
            <label className="lbl">{t("Client configuration for this host")}
              <textarea className="field mono" name="wireguard-config" rows={9} value={wgConfig} onChange={(e) => setWgConfig(e.target.value)} spellCheck={false}
                placeholder={"[Interface]\nPrivateKey = …\nAddress = 10.8.0.2/24\n\n[Peer]\nPublicKey = …\nAllowedIPs = 192.168.1.0/24\nEndpoint = vpn.example.com:51820"} />
              <span className="help">{t("Its allowed IPs must include your local network. Lines that run commands are refused.")}</span>
            </label>
          )}
          {via === "connected" && (
            <div className="stack small">
              <label className="lbl">{t("The host's address in your VPN")}<input className="field" name="vpn-address" value={vpnAddress} onChange={(e) => setVpnAddress(e.target.value)} placeholder={target.address} />
                <span className="help">{t("Leave empty if the address above is already the one in the VPN.")}</span></label>
              <p className="muted">{t("Your nodes and the host must reach each other in both directions (with NetBird or Tailscale: join your network with a routing peer, or install the client on your nodes). OpsTend checks this before joining.")}</p>
            </div>
          )}
          {via === "opstend" && planError && <div className="banner warn">{planError}</div>}
          {via === "opstend" && !plan && !planError && <Loading />}
          {via === "opstend" && plan?.existing && (
            <div className="stack" data-testid="vpn-plan">
              <p><Icon name="check" size={14} /> {t("OpsTend found your VPN service on {node}. The new host becomes a client of it.", { node: plan.names[plan.existing.hub_node] ?? plan.existing.hub_node })}</p>
              <p className="small muted">{t("Address in your network: {vip} · reachable at {endpoint}", { vip: plan.existing.vip.split("/")[0], endpoint: plan.existing.endpoint })}</p>
            </div>
          )}
          {via === "opstend" && plan && !plan.existing && chosen && (
            <div className="stack" data-testid="vpn-plan">
              <p>{t("No VPN yet: OpsTend sets up WireGuard as a service on the best host. You can move it later while it runs.")}</p>
              <label className="lbl">{t("Runs on")}
                <select className="field" value={hub || plan.hub.node_id} onChange={(e) => setHub(e.target.value)}>
                  {plan.candidates.filter((c) => c.usable).map((c, i) => <option key={c.node_id} value={c.node_id}>{c.name}{i === 0 ? ` (${t("recommended")})` : ""}</option>)}
                </select>
              </label>
              <ul className="small muted reasons">{chosen.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
              <label className="lbl">{t("Fixed address for the VPN in your network")}<input className="field" name="vip" value={vip || plan.vip || ""} onChange={(e) => setVip(e.target.value)} /></label>
              <p className="small muted">{t("This address moves with the service, so nothing else changes when it moves.")}</p>
            </div>
          )}
          {via === "opstend" && plan && (
            <fieldset className="choices" style={{ marginTop: 12 }}>
              <legend className="small"><b>{t("What may the new host reach?")}</b></legend>
              <label className="choice"><input type="radio" name="vpn-access" checked={access === "cluster"} onChange={() => setAccess("cluster")} />
                <span><b>{t("Only OpsTend")}</b><span className="small muted">{t("Recommended: it can be managed, but cannot reach anything else in your network.")}</span></span></label>
              <label className="choice"><input type="radio" name="vpn-access" checked={access === "network"} onChange={() => setAccess("network")} />
                <span><b>{t("My whole network")}</b><span className="small muted">{t("For trusted hosts, e.g. another site of yours. If it is taken over, so is access to your devices.")}</span></span></label>
            </fieldset>
          )}
          {via === "opstend" && plan && (
            <details style={{ marginTop: 10 }}>
              <summary className="small">{t("Connection direction")}</summary>
              <div className="stack" style={{ marginTop: 8 }}>
                <select className="field" name="direction" value={direction} onChange={(e) => setDirection(e.target.value)} aria-label={t("Connection direction")}>
                  <option value="auto">{t("Automatic")}</option>
                  <option value="hub_dials">{t("Your network connects to the host (public address, no router change)")}</option>
                  <option value="peer_dials">{t("The host connects to your network (port forward on the router)")}</option>
                </select>
                {direction !== "hub_dials" && <label className="lbl">{t("Public address of your network (only with a port forward)")}<input className="field" name="endpoint" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="home.example.net:51820" /></label>}
              </div>
            </details>
          )}
        </Card>
      )}
    </div>
  );
}

function ProxmoxLogin({ target, identity, onStart, onBack }: {
  target: Target; identity: { fingerprint: string }; onStart: (id: string) => void; onBack: () => void;
}) {
  const t = useT();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setError(null);
    try {
      const task = await api.post<Task>("/api/onboarding/proxmox", { address: target.address, password, fingerprint: identity.fingerprint });
      setPassword("");
      onStart(task.id);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Sign in once as root")} sub={t("OpsTend creates its own role and API token with only the rights it needs. The password is not stored.")}
      action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }} style={{ maxWidth: 420 }}>
        <label className="lbl">{t("Password of root@pam")}<input className="field" type="password" name="pve-password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" autoFocus /></label>
        {error && <div className="banner warn">{error}</div>}
        <div className="row"><button className="btn primary" disabled={!password} data-zorec="add-start"><Icon name="plus" size={14} />{t("Add the host")}</button></div>
      </form>
    </Card>
  );
}

function CommandCard({ onBack }: { onBack: () => void }) {
  const t = useT();
  const [command, setCommand] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    api.post<{ command: string }>("/api/onboarding/command").then((r) => setCommand(r.command), (e) => setError(String((e as Error).message)));
  }, []);
  return (
    <Card title={t("Run a command yourself")} sub={t("Paste it on the new host. The token works once, for 30 minutes.")} action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      {error && <div className="banner warn">{error}</div>}
      {command && (
        <div className="stack">
          <pre className="cmdout" data-testid="join-command">{command}</pre>
          <div className="row"><button className="btn primary" onClick={() => navigator.clipboard?.writeText(command).then(() => setCopied(true), () => undefined)}><Icon name="copy" size={14} />{copied ? t("Copied") : t("Copy")}</button></div>
        </div>
      )}
    </Card>
  );
}

function ConnectOpsTend({ target, identity, onStart, onBack }: {
  target: Target; identity: { fingerprint: string }; onStart: (id: string) => void; onBack: () => void;
}) {
  const t = useT();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setError(null);
    try {
      const task = await api.post<Task>("/api/onboarding/connect", { address: target.address, fingerprint: identity.fingerprint, setup_code: code.trim(), name: name.trim() });
      setCode("");
      onStart(task.id);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Connect this OpsTend")} sub={t("It becomes a node of yours. Its setup code proves that you may do that.")} action={<button className="btn small ghost" onClick={onBack}>{t("Back")}</button>}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <label className="lbl">{t("Setup code")}<input className="field mono" name="setup-code" value={code} onChange={(e) => setCode(e.target.value)} placeholder="XXXX-XXXX-XXXX" autoComplete="off" spellCheck={false} />
          <span className="help">{t("Shown at the end of the installation. On this machine, `sudo opstend setup-code` shows it again.")}</span></label>
        <details>
          <summary className="small">{t("Use another name for this machine")}</summary>
          <label className="lbl" style={{ marginTop: 8 }}>{t("Name")}<input className="field" name="node-name" value={name} onChange={(e) => setName(e.target.value)} /></label>
        </details>
        {error && <div className="banner warn">{error}</div>}
        <div className="row"><button className="btn primary" disabled={code.trim().length < 8}><Icon name="link" size={14} />{t("Connect")}</button></div>
      </form>
    </Card>
  );
}
