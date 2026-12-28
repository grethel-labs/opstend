import { useState } from "react";
import { api, type Job } from "../api";
import { useJobFlow } from "../components/jobFlow";
import { Button, Field, Link } from "../elements";
import { useCan, useT } from "../lib";

export type ContainersMissing = { settings: boolean; firewall: boolean };

type Net = { bridge: string; prefix: number; gateway: string; first: string; last: string; nameservers: string[] };
type Settings = { net: Net; storage: string; template_storage: string; host_address: string };
type Suggestion = { settings: Settings | null; missing: string[] };

const WHY_NONE: Record<string, string> = {
  disk_storage: "No storage for container disks has enough free space (at least 10 GB).",
  image_storage: "No storage for container images has enough free space (at least 2 GB).",
  network: "OpsTend could not read the network of this server: it needs a bridge with an address and a gateway.",
  addresses: "OpsTend found no block of free addresses next to each other in the network of this server.",
};

/** A Proxmox server that is not ready for containers yet: a suggestion a person confirms, and
 * the way to the firewall (#1006). */
export function ContainerSetup({ host, missing, onRead }: { host: string; missing: ContainersMissing; onRead: () => void }) {
  const t = useT();
  const operator = useCan("operator");
  const admin = useCan("admin");
  const [found, setFound] = useState<Suggestion | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Approved, the person stays in the installation, which asks for its preview again.
  const flow = useJobFlow(() => {
    window.setTimeout(onRead, 8000);
    return window.location.hash.slice(1);
  });
  const at = `/api/hosts/${encodeURIComponent(host)}/containers`;

  const suggest = async () => {
    setBusy(true);
    setError(null);
    try {
      setFound(await api.post<Suggestion>(`${at}/suggest`, {}));
      return { ok: true } as const;
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason } as const;
    } finally {
      setBusy(false);
    }
  };

  const lookAgain = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.post(`${at}/check`, {});
      onRead();
      return { ok: true } as const;
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason } as const;
    } finally {
      setBusy(false);
    }
  };

  const settings = found?.settings;
  const change = (patch: Partial<Settings>) => settings && setFound({ settings: { ...settings, ...patch }, missing: [] });
  const net = (patch: Partial<Net>) => settings && change({ net: { ...settings.net, ...patch } });

  return (
    <>
    <details className="app-advanced" data-testid="container-setup">
      <summary><b>{t("Set up Proxmox containers")}</b></summary>
      <div className="stack">
        {missing.settings && (
          <div className="banner info small">
            <p>{t("Containers on this server are not set up yet. OpsTend can suggest the settings; you check and confirm them.")}</p>
            <Button id="install/containers/suggest" name={busy ? t("Looking at the server…") : t("Suggest settings")} effect="change"
              call="POST /api/hosts/{}/containers/suggest" busy={busy} disabled={!operator && t("Your role may not do this.")} onPress={suggest} />
          </div>
        )}
        {error && <div className="banner warn small" role="alert">{error}</div>}
        {found && !settings && found.missing.map((code) => <div key={code} className="banner warn small">{WHY_NONE[code] ? t(WHY_NONE[code]) : code}</div>)}
        {missing.settings && settings && (
          <>
            <Field id="install/containers/bridge" name={t("Network bridge")} field="ct-bridge" mono value={settings.net.bridge} onChange={(v) => net({ bridge: v })} />
            <Field id="install/containers/gateway" name={t("Gateway")} field="ct-gateway" mono value={settings.net.gateway} onChange={(v) => net({ gateway: v })} />
            <Field id="install/containers/prefix" name={t("Network prefix")} field="ct-prefix" type="number" min={8} max={30} value={String(settings.net.prefix)} onChange={(v) => net({ prefix: Number(v) })} />
            <Field id="install/containers/first" name={t("First address for containers")} field="ct-first" mono value={settings.net.first} onChange={(v) => net({ first: v })} />
            <Field id="install/containers/last" name={t("Last address for containers")} field="ct-last" mono value={settings.net.last} onChange={(v) => net({ last: v })} />
            <Field id="install/containers/storage" name={t("Storage for container disks")} field="ct-storage" mono value={settings.storage} onChange={(v) => change({ storage: v })} />
            <p className="small muted">{t("These addresses were free just now. Your router must not hand them out itself: keep them outside its DHCP range.")}</p>
            <Button id="install/containers/apply" name={t("Set up containers")} effect="change" call="POST /api/hosts/{}/containers/jobs"
              disabled={!admin && t("Only an administrator may set this up.")} onPress={() => flow.start(() => api.post<Job>(`${at}/jobs`, settings))} />
          </>
        )}
        {missing.firewall && (
          <div className="banner warn small">
            {t("The Proxmox firewall of this server is off. Without it, a container is not shut off from your network.")}{" "}
            <Link id="install/containers/firewall" name={t("Open the Proxmox firewall")} to="/infra/clusters" />
          </div>
        )}
        <Button id="install/containers/look" name={t("Look at the server again")} effect="change"
          call="POST /api/hosts/{}/containers/check" busy={busy} disabled={!operator && t("Your role may not do this.")} onPress={lookAgain} />
      </div>
    </details>
    {flow.dialog}
    </>
  );
}
