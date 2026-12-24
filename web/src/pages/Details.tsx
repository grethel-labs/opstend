// The pages of one thing each, one file per kind.
import { useEffect } from "react";
import { api } from "../api";
import { Loading } from "../components/Loading";
import { go } from "../lib";

export { DeviceDetail } from "./details/device";
export { GuestDetail } from "./details/guest";
export { HostDetail } from "./details/host";

export function ObjectRedirect({ id }: { id: string }) {
  useEffect(() => {
    const enc = encodeURIComponent(id);
    // Network devices are named after the source that reports them best (unifi:, snmp:,
    // opnsense:, openwrt:, mikrotik:, router:).
    if (/^(unifi|snmp|opnsense|openwrt|mikrotik|router):/.test(id)) return go(`/devices/${enc}`);
    api.get(`/api/guests/${enc}`).then(() => go(`/guests/${enc}`), () => go(`/hosts/${enc}`));
  }, [id]);
  return <Loading />;
}
