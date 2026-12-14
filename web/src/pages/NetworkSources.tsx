import { useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, Pill } from "../components/ui";
import { useCan, useData, useLang, useRoute, useT, when, useTn } from "../lib";

type About = { label?: string; standard?: string; reads?: string[]; actions?: string[]; tested?: string; official?: boolean };
export type SourceInfo = {
  id: string; type: string; name: string; site: string | null; origin: "app" | "file" | "router" | "proxmox";
  ok: boolean | null; problem: string | null; gaps: string[]; counts: Record<string, number>;
  since?: string; kept?: boolean; deprecated_key?: string | null; host_id?: string; address?: string | null;
  capabilities: string[]; about: About;
};
type FieldSpec = { key: string; label: string; kind: "text" | "url" | "secret" | "number" | "choice" | "bool"; required: boolean; default: string | number | boolean | null; choices: string[]; help: string; when: [string, string] | null };
type SourceKind = { type: string; label: string; standard: string; reads: string[]; actions: string[]; fields: FieldSpec[]; tested: string; https: boolean; official: boolean };

/** The network sources, kept fresh. */
export function useSources() {
  return useData<SourceInfo[]>("/api/network/sources", ["tick"]);
}

/** Names of what a source reads and can change, in the reader's language. */
export function useSourceWords() {
  const t = useT();
  const reads: Record<string, string> = {
    devices: t("Devices"), ports: t("Ports"), links: t("Neighbours (LLDP)"), clients: t("Clients"),
    networks: t("Networks and VLANs"), firewall: t("Firewall rules"), port_forwards: t("Port forwards"),
    dhcp_leases: t("DHCP leases"), tunnels: t("VPN tunnels"),
  };
  const actions: Record<string, string> = {
    device_restart: t("Restart a device"), device_upgrade: t("Install firmware"), poe_cycle: t("Restart PoE on a port"),
    port_profile: t("Assign a port profile"), port_vlans: t("Change the VLANs of a port"), client_block: t("Block a client"),
    firewall_block: t("Block traffic between networks"),
  };
  const problems: Record<string, string> = {
    unreachable: t("The device does not answer at this address."),
    sign_in: t("The device refused the sign-in. Check user and password or key."),
    permission: t("Signed in, but the account may not read what OpsTend needs."),
    certificate: t("The device's certificate is not the one you confirmed."),
    answer: t("The device answered with something OpsTend does not understand."),
  };
  return { reads, actions, problems };
}

/** Every network source: UniFi, SNMP, OPNsense, OpenWrt, MikroTik and Linux routers. */
export function NetworkSources() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useSources();
  const words = useSourceWords();
  const [adding, setAdding] = useState(useRoute().params.has("type"));
  if (!data) return <Loading />;
  const origin = { app: t("added in the app"), file: t("from the configuration file"), router: t("a Linux machine OpsTend manages"), proxmox: t("a Proxmox system OpsTend uses") };
  return (
    <>
      <Card title={t("Network sources")} sub={t("Everything OpsTend knows about your network comes from these. Several sources are joined by MAC address, LLDP and address.")}
        action={isAdmin && !adding && <button className="btn small primary" name="add-source" onClick={() => setAdding(true)}><Icon name="plus" size={14} />{t("Add a network source")}</button>} flush>
        {data.length === 0 && <Empty>{t("No network source yet. Add your controller, firewall, router or a switch over SNMP.")}</Empty>}
        {data.map((s) => (
          <div key={s.id} className="item stack" data-testid={`source-${s.id}`}>
            <div className="row between">
              <b>{s.name} <span className="pill plain">{s.about.label ?? s.type}</span></b>
              <span className="row">
                {s.ok === true && <Pill state="ok">{t("read")}</Pill>}
                {s.ok === false && <Pill state="critical">{s.kept ? t("not answering, last data kept") : t("not answering")}</Pill>}
                {s.ok === null && <Pill state="unknown">{t("not read yet")}</Pill>}
                {s.origin === "app" && isAdmin && <button className="btn small danger" onClick={() => api.del(`/api/network/sources/${encodeURIComponent(s.id)}`).then(reload)}>{t("Remove")}</button>}
              </span>
            </div>
            <span className="small muted">{[s.address, s.site, origin[s.origin], s.since ? when(s.since, lang) : null].filter(Boolean).join(" · ")}</span>
            {s.problem && <div className="banner warn small">{words.problems[s.problem] ?? s.problem}</div>}
            {s.gaps.length > 0 && <span className="small">{t("Could not read: {parts}", { parts: s.gaps.map((g) => words.reads[g] ?? g).join(", ") })}</span>}
            {s.deprecated_key && <span className="small">{t("Written under the old key {key} of the configuration file. It still works; move it to integrations.network.", { key: s.deprecated_key })}</span>}
            <span className="small"><b>{t("Reads")}:</b> {(s.about.reads ?? []).map((r) => words.reads[r] ?? r).join(", ") || "–"}</span>
            <span className="small"><b>{t("Can change")}:</b> {(s.about.actions ?? []).map((a) => words.actions[a] ?? a).join(", ") || t("nothing (reads only)")}</span>
            <span className="small muted">{s.about.standard}{s.about.official === false ? ` · ${t("not the official interface")}` : ""} · {s.about.tested}</span>
            {s.counts.devices !== undefined && <span className="small muted">{t("{devices}, {clients}, {networks}", { devices: tn("{count} device", "{count} devices", s.counts.devices), clients: tn("{count} client", "{count} clients", s.counts.clients ?? 0), networks: tn("{count} network", "{count} networks", s.counts.networks ?? 0) })}</span>}
          </div>
        ))}
      </Card>
      {isAdmin && adding && <AddSource onDone={() => { setAdding(false); reload(); }} onCancel={() => setAdding(false)} />}
    </>
  );
}

function defaults(kind: SourceKind | undefined, url: string | null): Record<string, string | number | boolean> {
  const out: Record<string, string | number | boolean> = {};
  for (const f of kind?.fields ?? []) if (f.kind !== "secret" && f.default !== null) out[f.key] = f.default;
  if (url && kind?.fields.some((f) => f.key === "url")) out.url = url;
  return out;
}

/** Add a source of any kind, with the fields that kind needs. */
function AddSource({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const t = useT();
  const tn = useTn();
  const { params } = useRoute();
  const words = useSourceWords();
  const { data: kinds } = useData<SourceKind[]>("/api/network/source-types", []);
  const [type, setType] = useState(params.get("type") ?? "unifi");
  const [name, setName] = useState("");
  const [site, setSite] = useState("default");
  const [values, setValues] = useState<Record<string, string | number | boolean> | null>(null);
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [fingerprint, setFingerprint] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  if (!kinds) return <Loading />;
  const kind = kinds.find((k) => k.type === type) ?? kinds[0];
  const vals = values ?? defaults(kind, params.get("url"));
  const shown = kind.fields.filter((f) => !f.when || String(vals[f.when[0]] ?? "") === f.when[1]);
  const officialUnifi = kind.type === "unifi" && vals.unifi_auth === "api_key" && !vals.unifi_private;
  const actions = officialUnifi ? kind.actions.filter((a) => a === "device_restart" || a === "poe_cycle") : kind.actions;
  const url = String(vals.url ?? "");
  const https = kind.https && url.startsWith("https://");
  const choose = (next: string) => { setType(next); setValues(defaults(kinds.find((k) => k.type === next), null)); setSecrets({}); setFingerprint(null); setConfirmed(false); setNote(null); };
  const set = (key: string, value: string | number | boolean) => { setValues({ ...vals, [key]: value }); if (key === "url") { setFingerprint(null); setConfirmed(false); } };

  async function check() {
    setNote(null);
    try {
      setFingerprint((await api.post<{ fingerprint: string }>("/api/network/sources/certificate", { url })).fingerprint);
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    }
  }
  async function add() {
    setBusy(true);
    setNote(null);
    try {
      const shownKeys = new Set(shown.map((f) => f.key));
      const plain = Object.fromEntries(Object.entries(vals).filter(([k]) => shownKeys.has(k) && vals[k] !== ""));
      const hidden = Object.fromEntries(Object.entries(secrets).filter(([k, v]) => shownKeys.has(k) && v));
      const done = await api.post<{ id: string; counts: Record<string, number> }>("/api/network/sources", { type: kind.type, name, site, values: plain, secrets: hidden, fingerprint: https ? fingerprint : null });
      setNote({ ok: true, text: t("Added. {devices} and {clients} read.", { devices: tn("{count} device", "{count} devices", done.counts.devices ?? 0), clients: tn("{count} client", "{count} clients", done.counts.clients ?? 0) }) });
      onDone();
    } catch (e) {
      setNote({ ok: false, text: String((e as Error).message) });
    } finally {
      setBusy(false);
    }
  }

  const ready = name.trim() !== "" && (!https || (fingerprint !== null && confirmed));
  return (
    <Card title={t("Add a network source")} sub={t("OpsTend reads the source once with what you enter, and keeps the secrets sealed only when that worked.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (ready) add(); }}>
        <label className="lbl">{t("Kind")}
          <select className="field" name="source-type" value={kind.type} onChange={(e) => choose(e.target.value)}>
            {kinds.map((k) => <option key={k.type} value={k.type}>{k.label}</option>)}
          </select>
          <span className="help">{kind.standard} · {kind.tested}</span>
        </label>
        <div className="small"><b>{t("Reads")}:</b> {kind.reads.map((r) => words.reads[r] ?? r).join(", ")} · <b>{t("Can change")}:</b> {actions.map((a) => words.actions[a] ?? a).join(", ") || t("nothing (reads only)")}</div>
        {kind.official === false && !officialUnifi && <div className="banner warn small">{t("This kind uses an interface the maker does not document. It can change with any update of the device.")}</div>}
        <div className="row">
          <label className="lbl" style={{ flex: 2 }}>{t("Name")}<input className="field" name="source-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={60} /></label>
          <label className="lbl" style={{ flex: 1 }}>{t("Site")}<input className="field" name="source-site" value={site} onChange={(e) => setSite(e.target.value)} maxLength={60} /></label>
        </div>
        {shown.map((f) => (
          f.kind === "bool"
            ? <label key={f.key} className="chk"><input type="checkbox" name={`source-${f.key}`} checked={Boolean(vals[f.key])} onChange={(e) => set(f.key, e.target.checked)} />{f.label}</label>
            : <label key={f.key} className="lbl">{f.label}{!f.required && <span className="muted"> ({t("optional")})</span>}
              {f.kind === "choice"
                ? <select className="field" name={`source-${f.key}`} value={String(vals[f.key] ?? "")} onChange={(e) => set(f.key, e.target.value)}>{f.choices.map((c) => <option key={c} value={c}>{c === "api_key" ? t("API key") : c === "password" ? t("Password") : c}</option>)}</select>
                : f.kind === "secret"
                  ? <input className="field" name={`source-${f.key}`} type="password" autoComplete="off" value={secrets[f.key] ?? ""} onChange={(e) => setSecrets({ ...secrets, [f.key]: e.target.value })} />
                  : <input className="field" name={`source-${f.key}`} inputMode={f.kind === "number" ? "numeric" : undefined} value={String(vals[f.key] ?? "")} onChange={(e) => set(f.key, f.kind === "number" ? Number(e.target.value.replace(/\D/g, "")) : e.target.value)} />}
              {f.help && <span className="help">{f.help}</span>}
            </label>
        ))}
        {kind.type === "snmp" && vals.version === "2c" && <div className="banner warn small">{t("SNMP 2c sends the community in plain text and cannot be encrypted. Use version 3 where the device offers it.")}</div>}
        {kind.https && url.startsWith("http://") && <div className="banner warn small">{t("Without https, the password travels readable. Use this only inside a network you trust.")}</div>}
        {https && (fingerprint === null
          ? <div><button type="button" className="btn" name="source-check" onClick={check} disabled={!url}>{t("Check the certificate")}</button></div>
          : <div className="stack">
              <span className="small">{t("Compare this fingerprint with the one the device shows:")}</span>
              <code className="mono small" data-testid="source-fingerprint">{fingerprint}</code>
              <label className="chk"><input type="checkbox" name="source-confirm" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{t("It is the same; trust exactly this certificate")}</label>
            </div>)}
        {note && <div className={`banner ${note.ok ? "ok" : "warn"} small`}>{note.text}</div>}
        <div className="row">
          <button className="btn primary" name="source-add" disabled={!ready || busy}>{busy ? t("Reading…") : t("Read and add")}</button>
          <button type="button" className="btn" onClick={onCancel}>{t("Cancel")}</button>
        </div>
      </form>
    </Card>
  );
}
