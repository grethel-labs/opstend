// A machine as a box with what runs on it.
import type { Guest, Host } from "../../api";
import { platformLabel } from "../../api";
import { useT, useTn } from "../../lib";
import { HostBox, type Thing } from "../../look/drawings";
import { guestKind, useStates } from "./words";

/** `room`: how many guests the box shows; the rest is one link to where all are listed.
 * `id` is what the links in the box are called below; `linked` makes the machine's name one. */
export function MachineBox({ id, host, guests, room, rest, linked = false }: { id: string; host: Host; guests: Guest[]; room: number; rest: string; linked?: boolean }) {
  const t = useT();
  const tn = useTn();
  const states = useStates();
  const running = guests.filter((g) => !g.template);
  const shown = running.length > room ? running.slice(0, room) : running;
  const left = running.length - shown.length;
  const inside: Thing[] = shown.map((g) => ({
    key: g.id, name: g.name, note: guestKind(g), state: states.guest(g),
    to: { id: `${id}/${g.id}`, path: `/guests/${encodeURIComponent(g.id)}` },
  }));
  if (left > 0) inside.push({ key: "more", name: tn("{count} more VM or container", "{count} more VMs and containers", left), to: { id: `${id}/more`, path: rest } });
  const state = states.host(host);
  return (
    <HostBox
      label={t("{name}: {state}. VMs and containers: {count}", { name: host.name, state: state.word, count: running.length })}
      host={{ key: host.id, name: host.name, state, note: `${platformLabel(host)} · ${host.os} · ${host.address} · ${host.site}`, to: linked ? { id: `${id}/open`, path: `/hosts/${encodeURIComponent(host.id)}` } : undefined }}
      inside={inside}
    />
  );
}
