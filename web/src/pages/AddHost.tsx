import { useCallback, useEffect, useState } from "react";
import { api, onLive } from "../api";
import { AdoptGuests } from "../components/AdoptGuests";
import { Icon } from "../components/Icon";
import { Loading } from "../components/Loading";
import { Button, Choice, Field, Link, List, Section, Text, type ActionResult } from "../elements";
import { go, useCan, useData, useRoute, useT } from "../lib";
import { Stations } from "../look/drawings";
import "./systems/systems.css";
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

/** What a request that failed says, for the page and for whoever asked for the action. */
const failed = (e: unknown, say: (reason: string) => void): ActionResult => {
  const reason = String((e as Error).message);
  say(reason);
  return { ok: false, reason };
};

const Back = ({ id, onBack }: { id: string; onBack: () => void }) => {
  const t = useT();
  return <Button id={`${id}/back`} name={t("Back")} effect="look" look="quiet" small onPress={onBack} />;
};

const Warn = ({ children }: { children: string }) => <div className="banner warn" role="alert">{children}</div>;

const Waiting = ({ children }: { children: string }) => <p className="muted" role="status"><span className="spinner" /> {children}</p>;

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

  if (!isAdmin) return <Text id="systems/add/admins" name={t("Only administrators can add hosts.")}><div className="banner warn">{t("Only administrators can add hosts.")}</div></Text>;

  function reset() {
    setTarget(null);
    setIdentity(null);
    setConfirmed(false);
    setTaskId(null);
  }

  const step = taskId ? 3 : confirmed ? 2 : target ? 1 : 0;
  const names = [t("Choose"), t("Confirm identity"), t("Sign in once"), t("Done")];
  const ways: { key: Where; icon: string; name: string; say: string; sends?: string }[] = [
    { key: "lan", icon: "search", sends: "POST /api/onboarding/scan", name: t("In my network"), say: t("Search the local network for Proxmox and Linux hosts.") },
    { key: "external", icon: "link", name: t("External host"), say: t("A server elsewhere, e.g. a VPS or another site. It connects through a VPN that OpsTend finds or sets up.") },
    { key: "command", icon: "terminal", sends: "POST /api/onboarding/command", name: t("Run a command yourself"), say: t("One line to paste on a Linux host in your network. No password needed here.") },
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="systems/add/systems" name={t("Hosts")} to="/infra" /></div>
          <h1>{t("Add a host")}</h1>
          <Text id="systems/add/about" name={t("Add a host")} quiet>{t("OpsTend finds the host, you confirm it is the right one and sign in once. Passwords are used for this setup only and never stored.")}</Text>
        </div>
      </div>
      {where !== "command" && (
        <div className="add-way">
          <Stations done={task?.state === "done" ? names.length : step} total={names.length} label={names[step]} />
          <p><b>{t("Step {step} of {total}: {name}", { step: step + 1, total: names.length, name: names[step] })}</b>{step + 1 < names.length && <span className="muted"> · {t("Then: {name}", { name: names[step + 1] })}</span>}</p>
        </div>
      )}

      {!where && (
        <div className="add-ways">
          {ways.map((w) => (
            <Button key={w.key} id={`systems/add/way/${w.key}`} name={w.name}
              {...(w.sends ? { effect: "change" as const, call: w.sends, onPress: async () => { setWhere(w.key); return { ok: true as const }; } } : { effect: "look" as const, onPress: () => setWhere(w.key) })}>
              <span className="add-tile">
                <span className="row"><Icon name={w.icon} /><b>{w.name}</b></span>
                <span className="small">{w.say}</span>
              </span>
            </Button>
          ))}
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
        <Section id="systems/add/task" name={task?.title ?? t("Adding the host")}>
          {task ? <TaskSteps task={task} /> : <Loading />}
          {task?.state === "done" && (
            <div className="row add-next">
              {task.result.host_id ? <Button id="systems/add/task/open" name={t("Open the host")} look="primary" effect="look" onPress={() => go(`/hosts/${encodeURIComponent(String(task.result.host_id))}`)} /> : null}
              {where === "external" && <Link id="systems/add/task/vpn" name={t("Show the VPN")} look="plain" to="/network/vpn" />}
              <Button id="systems/add/task/another" name={t("Add another host")} effect="look" onPress={() => { reset(); setWhere(null); }} />
            </div>
          )}
          {task?.state === "failed" && (
            <div className="row add-next">
              <Button id="systems/add/task/retry" name={t("Try again")} look="primary" effect="look" onPress={() => setTaskId(null)} />
              <Button id="systems/add/task/over" name={t("Start over")} effect="look" onPress={reset} />
            </div>
          )}
        </Section>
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

  const start = useCallback(async (list: string[]): Promise<ActionResult> => {
    setError(null);
    try {
      const r = await api.post<Task>("/api/onboarding/scan", { networks: list });
      setTaskId(r.id);
      return { ok: true };
    } catch (e) {
      return failed(e, setError);
    }
  }, []);
  const again = () => start(networks.split(",").map((s) => s.trim()).filter(Boolean));

  useEffect(() => {
    if (overview && !taskId && !initialAddress) {
      setNetworks(overview.networks.join(", "));
      void start(overview.networks);
    }
  }, [overview]); // eslint-disable-line react-hooks/exhaustive-deps

  const label = (c: Candidate) => ({ proxmox: "Proxmox VE", linux: c.os ?? "Linux", unifi: "UniFi", "opstend-node": "OpsTend", other: t("Other system") }[c.kind]);
  const pick = async (): Promise<ActionResult> => { if (manual.trim()) onPick({ address: manual.trim(), kind, name: null }); return { ok: true }; };

  return (
    <Section id="systems/add/search" name={t("Hosts in your network")} sub={t("Reads only public greetings in private networks. Nothing is changed.")}
      action={<Back id="systems/add/search" onBack={onBack} />}>
      <form className="row add-line" onSubmit={(e) => { e.preventDefault(); void again(); }}>
        <Field id="systems/add/search/networks" name={t("Networks")} field="networks" value={networks} onChange={setNetworks} placeholder="192.168.1.0/24" />
        <Button id="systems/add/search/again" name={t("Search again")} icon="refresh" effect="change" call="POST /api/onboarding/scan" asks={networks.trim() ? t("OpsTend searches these networks for hosts: {networks}", { networks }) : undefined} submit busy={task?.state === "running"} onPress={again} />
      </form>
      {error && <Warn>{error}</Warn>}
      {task?.state === "failed" && <Warn>{task.error}</Warn>}
      {(task?.state === "running" || (!task && !initialAddress)) && !error && <Waiting>{t("Searching …")}</Waiting>}
      <List id="systems/add/search/hosts" name={t("Hosts in your network")} data-testid="candidates" items={found}
        idOf={(c) => c.address} nameOf={(c) => c.name ?? c.address}
        empty={task?.state === "done" ? t("Nothing found. Check the network, or enter the address below.") : undefined}>
        {(c) => {
          const waiting = c.kind === "opstend-node" && c.detail.state === "fresh";
          const addable = !c.managed && (waiting || c.kind === "linux" || c.kind === "proxmox");
          const source = !c.managed && c.kind === "unifi";
          const id = `systems/add/search/hosts/${c.address}`;
          return (
            <>
              <Icon name={KIND_ICON[c.kind] ?? "box"} size={22} />
              <span className="add-who"><b>{c.name ?? c.address}</b><span className="small muted">{c.address} · {waiting ? t("OpsTend, waiting to be connected") : label(c)}</span></span>
              {c.managed ? <span className="pill ok">{t("already added")}</span>
                : source ? <Button id={`${id}/add`} name={t("add as a network source")} effect="look" small onPress={() => go(`/network/sources?type=unifi&url=${encodeURIComponent(`https://${c.address}`)}`)} />
                : addable ? <Button id={`${id}/add`} name={waiting ? t("Connect") : t("Add")} look="primary" small icon="plus" effect="change" call="POST /api/onboarding/fingerprint" asks={t("OpsTend asks {address} for its key.", { address: c.address })}
                  onPress={async () => { onPick({ address: c.address, kind: waiting ? "opstend" : c.kind === "proxmox" ? "proxmox" : "linux", name: c.name }); return { ok: true }; }} />
                : c.kind === "opstend-node" ? <span className="pill plain">{t("has its own account")}</span> : null}
            </>
          );
        }}
      </List>
      <details open={initialAddress ? true : undefined}>
        <summary className="small">{t("The host is not listed")}</summary>
        <form className="row add-line" onSubmit={(e) => { e.preventDefault(); void pick(); }}>
          <Field id="systems/add/search/address" name={t("Address or name")} field="manual-address" share="value" value={manual} onChange={setManual} />
          <Choice id="systems/add/search/kind" name={t("Kind")} value={kind} onChange={(v) => setKind(v as "linux" | "proxmox")} options={[{ value: "linux", name: "Linux" }, { value: "proxmox", name: "Proxmox VE" }]} />
          <Button id="systems/add/search/next" name={t("Next")} look="primary" effect="change" call="POST /api/onboarding/fingerprint" asks={t("OpsTend asks {address} for its key.", { address: manual.trim() })} submit disabled={!manual.trim() && t("Enter the address first.")} onPress={pick} />
        </form>
      </details>
    </Section>
  );
}

function External({ initialAddress, onPick, onBack }: { initialAddress: string; onPick: (t: Target) => void; onBack: () => void }) {
  const t = useT();
  const [address, setAddress] = useState(initialAddress);
  const pick = async (): Promise<ActionResult> => { if (address.trim()) onPick({ address: address.trim(), kind: "linux", name: null }); return { ok: true }; };
  return (
    <Section id="systems/add/external" name={t("External host")} sub={t("It gets a WireGuard connection to your network first; everything else, including OpsTend itself, goes through that tunnel.")}
      action={<Back id="systems/add/external" onBack={onBack} />}>
      <form className="row add-line" onSubmit={(e) => { e.preventDefault(); void pick(); }}>
        <Field id="systems/add/external/address" name={t("Public address or name (SSH)")} field="external-address" share="value" value={address} onChange={setAddress} placeholder="vps.example.com" autoFocus />
        <Button id="systems/add/external/next" name={t("Next")} look="primary" effect="change" call="POST /api/onboarding/fingerprint" asks={t("OpsTend asks {address} for its key.", { address: address.trim() })} submit disabled={!address.trim() && t("Enter the address first.")} onPress={pick} />
      </form>
    </Section>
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
    <Section id="systems/add/identity" name={t("Is this the right host?")} sub={target.name ? `${target.name} · ${target.address}` : target.address}
      action={<Back id="systems/add/identity" onBack={onBack} />}>
      {error && <Warn>{error}</Warn>}
      {!identity && !error && <Waiting>{t("Reading the identity …")}</Waiting>}
      {identity && (
        <div className="stack">
          <Text id="systems/add/identity/fingerprint" name={t("Fingerprint")} value={identity.fingerprint}>
            <code className="fingerprint" data-testid="fingerprint">{identity.fingerprint}</code>
          </Text>
          <p className="small muted">
            {target.kind === "opstend"
              ? t("Compare it on the new machine: sudo openssl x509 -in /etc/opstend/tls.crt -noout -fingerprint -sha256")
              : target.kind === "proxmox"
              ? t("Compare it with the host: Proxmox web interface → node → System → Certificates (pveproxy-ssl.pem or pve-ssl.pem).")
              : t("Compare it on the host if you can: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub")}
          </p>
          <div className="row"><Button id="systems/add/identity/yes" name={t("Yes, this is my host")} look="primary" icon="check" effect="draft" by="person" onPress={onConfirm} /></div>
        </div>
      )}
    </Section>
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

  async function suggestName(): Promise<ActionResult> {
    setError(null);
    try {
      const suggestion = await api.post<{ name: string }>("/api/onboarding/linux/name", loginBody());
      setName(suggestion.name);
      return { ok: true };
    } catch (e) {
      return failed(e, setError);
    }
  }

  async function submit(): Promise<ActionResult> {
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
      return { ok: true };
    } catch (e) {
      return failed(e, setError);
    }
  }

  const chosen = plan?.candidates.find((c) => c.node_id === (hub || plan.hub.node_id));
  const noLogin = (!secret || !user) && t("Enter the user name and the password or key first.");
  const login = "systems/add/login";
  const vpn = "systems/add/vpn";

  return (
    <div className={external ? "halves" : "grid"}>
      <Section id={login} name={t("Sign in once")} sub={t("Root, or a user with sudo. Used for this setup only.")} action={<Back id={login} onBack={onBack} />}>
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <Field id={`${login}/user`} name={t("User name")} field="ssh-user" value={user} onChange={setUser} autoComplete="off" />
          <Field id={`${login}/name`} name={t("OpsTend node name")} field="opstend-node-name" share="value" value={name} onChange={setName} maxLength={39} pattern={"[A-Za-z0-9][A-Za-z0-9\\-]*"} placeholder={t("Use the host name")} />
          <Choice id={`${login}/method`} name={t("Sign-in method")} look="chips" value={auth} onChange={(v) => setAuth(v as "password" | "key")}
            options={[{ value: "password", name: t("Password") }, { value: "key", name: t("Private key") }]} />
          {auth === "password"
            ? <Field key="password" id={`${login}/password`} name={t("Password")} type="password" field="ssh-password" value={secret} onChange={setSecret} autoComplete="new-password" />
            : <Field key="key" id={`${login}/key`} name={t("Private key (unencrypted, for this setup only)")} secret lines={5} field="ssh-key" value={secret} onChange={setSecret} />}
          {error && <Warn>{error}</Warn>}
          <div className="row">
            <Button id={`${login}/suggest`} name={t("Suggest a node name")} effect="draft" call="POST /api/onboarding/linux/name" disabled={noLogin} onPress={suggestName} />
            <Button id={`${login}/start`} name={t("Add the host")} look="primary" icon="plus" effect="change" call="POST /api/onboarding/linux" submit
              disabled={noLogin || (external && via === "wireguard" && !wgConfig.trim() && t("Paste the WireGuard configuration first."))} onPress={submit} />
          </div>
        </form>
      </Section>
      {external && (
        <Section id={vpn} name={t("VPN")} sub={t("How the new host reaches your network")}>
          <div className="stack">
            <Choice id={`${vpn}/trust`} name={t("How far do you trust this machine?")} look="list" field="host-trust" value={trust} onChange={(v) => setTrust(v as "managed" | "member")}
              options={[
                { value: "managed", name: t("Managed (recommended)"), help: t("It gets the same updates, backups and applications, but only carries out. A break-in there cannot decide anything about your other machines.") },
                { value: "member", name: t("Fully trusted"), help: t("It may become a controller and take over applications when another host fails, e.g. in a cluster of rented servers. Whoever takes it over controls the whole fleet.") },
              ]} />
            <Choice id={`${vpn}/via`} name={t("How the new host reaches your network")} look="list" field="vpn-via" value={via} onChange={(v) => setVia(v as Via)}
              options={[
                { value: "opstend", name: t("OpsTend's VPN"), help: t("Recommended: WireGuard, set up and kept running by OpsTend.") },
                { value: "wireguard", name: t("My own WireGuard server"), help: t("For example wg-easy, OPNsense or a Fritz!Box: paste the client configuration it made for this host.") },
                { value: "connected", name: t("It is already connected"), help: t("Any VPN already on the host, such as NetBird, Tailscale or OpenVPN.") },
              ]} />
            {plan?.found && plan.found.length > 0 && (
              <p className="small banner" data-testid="vpn-found">
                {t("Found in your network: {list}. To use it, choose your own WireGuard server or “already connected”.", { list: plan.found.map((f) => `${f.name} (${f.host})`).join(", ") })}
              </p>
            )}
            {via === "wireguard" && (
              <Field id={`${vpn}/config`} name={t("Client configuration for this host")} secret lines={9} mono field="wireguard-config" value={wgConfig} onChange={setWgConfig} spellCheck={false}
                placeholder={"[Interface]\nPrivateKey = …\nAddress = 10.8.0.2/24\n\n[Peer]\nPublicKey = …\nAllowedIPs = 192.168.1.0/24\nEndpoint = vpn.example.com:51820"}
                help={t("Its allowed IPs must include your local network. Lines that run commands are refused.")} />
            )}
            {via === "connected" && (
              <>
                <Field id={`${vpn}/address`} name={t("The host's address in your VPN")} field="vpn-address" share="value" value={vpnAddress} onChange={setVpnAddress} placeholder={target.address}
                  help={t("Leave empty if the address above is already the one in the VPN.")} />
                <p className="muted small">{t("Your nodes and the host must reach each other in both directions (with NetBird or Tailscale: join your network with a routing peer, or install the client on your nodes). OpsTend checks this before joining.")}</p>
              </>
            )}
            {via === "opstend" && planError && <Warn>{planError}</Warn>}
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
                <Choice id={`${vpn}/hub`} name={t("Runs on")} value={hub || plan.hub.node_id} onChange={setHub}
                  options={plan.candidates.filter((c) => c.usable).map((c, i) => ({ value: c.node_id, name: i === 0 ? `${c.name} (${t("recommended")})` : c.name }))} />
                <ul className="small muted reasons">{chosen.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
                <Field id={`${vpn}/vip`} name={t("Fixed address for the VPN in your network")} field="vip" share="value" value={vip || plan.vip || ""} onChange={setVip} />
                <p className="small muted">{t("This address moves with the service, so nothing else changes when it moves.")}</p>
              </div>
            )}
            {via === "opstend" && plan && (
              <Choice id={`${vpn}/access`} name={t("What may the new host reach?")} look="list" field="vpn-access" value={access} onChange={(v) => setAccess(v as "cluster" | "network")}
                options={[
                  { value: "cluster", name: t("Only OpsTend"), help: t("Recommended: it can be managed, but cannot reach anything else in your network.") },
                  { value: "network", name: t("My whole network"), help: t("For trusted hosts, e.g. another site of yours. If it is taken over, so is access to your devices.") },
                ]} />
            )}
            {via === "opstend" && plan && (
              <details>
                <summary className="small">{t("Connection direction")}</summary>
                <div className="stack add-more">
                  <Choice id={`${vpn}/direction`} name={t("Connection direction")} labelHidden field="direction" value={direction} onChange={setDirection}
                    options={[
                      { value: "auto", name: t("Automatic") },
                      { value: "hub_dials", name: t("Your network connects to the host (public address, no router change)") },
                      { value: "peer_dials", name: t("The host connects to your network (port forward on the router)") },
                    ]} />
                  {direction !== "hub_dials" && <Field id={`${vpn}/endpoint`} name={t("Public address of your network (only with a port forward)")} field="endpoint" share="value" value={endpoint} onChange={setEndpoint} placeholder="home.example.net:51820" />}
                </div>
              </details>
            )}
          </div>
        </Section>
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
  async function submit(): Promise<ActionResult> {
    setError(null);
    try {
      const task = await api.post<Task>("/api/onboarding/proxmox", { address: target.address, password, fingerprint: identity.fingerprint });
      setPassword("");
      onStart(task.id);
      return { ok: true };
    } catch (e) {
      return failed(e, setError);
    }
  }
  return (
    <Section id="systems/add/proxmox" name={t("Sign in once as root")} sub={t("OpsTend creates its own role and API token with only the rights it needs. The password is not stored.")}
      action={<Back id="systems/add/proxmox" onBack={onBack} />}>
      <form className="stack add-narrow" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field id="systems/add/proxmox/password" name={t("Password of root@pam")} type="password" field="pve-password" value={password} onChange={setPassword} autoComplete="new-password" autoFocus />
        {error && <Warn>{error}</Warn>}
        <div className="row"><Button id="systems/add/proxmox/start" name={t("Add the host")} look="primary" icon="plus" effect="change" call="POST /api/onboarding/proxmox" submit
          disabled={!password && t("Enter the password first.")} onPress={submit} /></div>
      </form>
    </Section>
  );
}

/** With an authority for the web certificates: what a computer that joins gets from it. */
function AuthorityNote() {
  const t = useT();
  const { data } = useData<{ authority: unknown }>("/api/web-certificate/authority");
  if (!data?.authority) return null;
  return <p className="small muted" data-testid="join-authority">{t("The new computer gets its certificate from your authority by itself, for its address. Under a name the authority does not cover, browsers warn until you make a new one (API access).")}</p>;
}

function CommandCard({ onBack }: { onBack: () => void }) {
  const t = useT();
  const [command, setCommand] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    api.post<{ command: string; note?: string }>("/api/onboarding/command").then((r) => { setCommand(r.command); setNote(r.note ?? ""); }, (e) => setError(String((e as Error).message)));
  }, []);
  return (
    <Section id="systems/add/command" name={t("Run a command yourself")} sub={t("Paste it on the new host. The token works once, for 30 minutes.")} action={<Back id="systems/add/command" onBack={onBack} />}>
      {error && <Warn>{error}</Warn>}
      {command && (
        <div className="stack">
          <pre className="cmdout" data-testid="join-command">{command}</pre>
          {note && <Warn>{note}</Warn>}
          <AuthorityNote />
          <div className="row"><Button id="systems/add/command/copy" name={copied ? t("Copied") : t("Copy")} look="primary" icon="copy" effect="look" onPress={() => navigator.clipboard?.writeText(command).then(() => setCopied(true), () => undefined)} /></div>
        </div>
      )}
    </Section>
  );
}

function ConnectOpsTend({ target, identity, onStart, onBack }: {
  target: Target; identity: { fingerprint: string }; onStart: (id: string) => void; onBack: () => void;
}) {
  const t = useT();
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function submit(): Promise<ActionResult> {
    setError(null);
    try {
      const task = await api.post<Task>("/api/onboarding/connect", { address: target.address, fingerprint: identity.fingerprint, setup_code: code.trim(), name: name.trim() });
      setCode("");
      onStart(task.id);
      return { ok: true };
    } catch (e) {
      return failed(e, setError);
    }
  }
  return (
    <Section id="systems/add/connect" name={t("Connect this OpsTend")} sub={t("It becomes a node of yours. Its setup code proves that you may do that.")} action={<Back id="systems/add/connect" onBack={onBack} />}>
      <form className="stack add-narrow" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <Field id="systems/add/connect/code" name={t("Setup code")} secret mono field="setup-code" value={code} onChange={setCode} placeholder="XXXX-XXXX-XXXX" autoComplete="off" spellCheck={false}
          help={t("Shown at the end of the installation. On this machine, `sudo opstend setup-code` shows it again.")} />
        <details>
          <summary className="small">{t("Use another name for this machine")}</summary>
          <div className="add-more"><Field id="systems/add/connect/name" name={t("Name")} field="node-name" share="value" value={name} onChange={setName} /></div>
        </details>
        {error && <Warn>{error}</Warn>}
        <div className="row"><Button id="systems/add/connect/start" name={t("Connect")} look="primary" icon="link" effect="change" call="POST /api/onboarding/connect" submit
          disabled={code.trim().length < 8 && t("Enter the setup code first.")} onPress={submit} /></div>
      </form>
    </Section>
  );
}
