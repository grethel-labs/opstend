// How the disks of a machine are divided (issue #430, stage 1): blocks that lie on one another,
// each with what is written, assigned and free. Read when it is asked for; nothing on the
// machine is changed. Names in it are chosen by others and shown as text.
import { useState } from "react";
import { Button, List, Section, State, Text } from "../elements";
import { gb, useData, useT } from "../lib";
import "./hoststorage.css";

type Kind = "disk" | "partition" | "device" | "group" | "pool" | "volume" | "filesystem" | "swap" | "network";
type Block = {
  id: number; kind: Kind; name: string; on: number[];
  /** Bytes; null or missing: not known, which is never the same as nothing. */
  size?: number | null; used?: number | null; assigned?: number | null; free?: number | null;
  level: "low" | "ok" | null; metadata_percent?: number | null; health?: string; shared_free?: boolean;
  fstype?: string; holds?: string[]; guest?: { id: string; name: string } | null;
};
type Storage =
  | { known: false; reason: string }
  | { known: true; nodes: Block[]; unknown: { source: string }[]; truncated: boolean };

/** What the bar of a block is made of: written, assigned (nothing written there, or for a group
 * not known), kept back by the filesystem, free. */
type Part = { key: "written" | "empty" | "kept" | "free"; bytes: number };

const bytes = (n: number) => gb(Math.round(n / 1048576));
const known = (n: number | null | undefined): n is number => typeof n === "number";

function partsOf(b: Block): Part[] {
  const { kind, size, used, assigned, free } = b;
  if (!known(size) || size <= 0) return [];
  if (kind === "group") return known(assigned) ? [{ key: "empty", bytes: assigned }, { key: "free", bytes: size - assigned }] : [];
  if (!["pool", "volume", "filesystem"].includes(kind) || !known(used)) return [];
  if (kind === "volume") return [{ key: "written", bytes: used }, { key: "empty", bytes: size - used }];
  if (kind === "filesystem") {
    const left = known(free) ? free : size - used;
    return [{ key: "written", bytes: used }, { key: "kept", bytes: size - used - left }, { key: "free", bytes: left }];
  }
  const empty = known(assigned) ? Math.max(0, Math.min(assigned, size) - used) : 0;
  return [{ key: "written", bytes: used }, { key: "empty", bytes: empty }, { key: "free", bytes: size - used - empty }];
}

export function HostStorage({ hostId }: { hostId: string }) {
  const t = useT();
  const [shown, setShown] = useState(false);
  const { data, error } = useData<Storage>(shown ? `/api/hosts/${encodeURIComponent(hostId)}/storage` : null, []);
  const title = t("Storage space");
  return (
    <Section id="host/storage" name={title}>
      {!shown ? (
        <div><Button id="host/storage/show" name={t("Show how the disks are divided")} effect="look" onPress={() => setShown(true)} /></div>
      ) : error ? (
        <Text id="host/storage/error" name={title}>{error}</Text>
      ) : !data ? (
        <Text id="host/storage/reading" name={title} quiet>{t("Reading the disks …")}</Text>
      ) : !data.known ? (
        <Text id="host/storage/unknown" name={title} quiet>{data.reason}</Text>
      ) : (
        <Blocks data={data} />
      )}
    </Section>
  );
}

function Blocks({ data }: { data: Extract<Storage, { known: true }> }) {
  const t = useT();
  const title = t("Storage space");
  const all = data.nodes;
  const byId = new Map(all.map((b) => [b.id, b]));
  // A block over several others stands once, under the first of them, and names the rest.
  const under = new Map<number | null, Block[]>();
  for (const b of all) {
    const first = b.on.find((id) => byId.has(id)) ?? null;
    under.set(first, [...(under.get(first) ?? []), b]);
  }
  const keys = new Map<number, string>();
  const taken = new Map<string, number>();
  for (const b of all) {
    const key = `${b.kind}-${b.name.replaceAll("/", "_")}`;
    const before = taken.get(key) ?? 0;
    taken.set(key, before + 1);
    keys.set(b.id, before ? `${key}-${before + 1}` : key);
  }
  const largest = Math.max(1, ...all.map((b) => b.size ?? 0));

  const kinds: Record<Kind, string> = {
    disk: t("Disk"), partition: t("Partition"), device: t("Device"), group: t("Volume group"), pool: t("Pool"),
    volume: t("Volume"), filesystem: t("Filesystem"), swap: t("Swap space"), network: t("Network share, not looked into"),
  };
  const holds: Record<string, string> = { system: t("system"), apps: t("apps"), backups: t("backups"), opstend: t("OpsTend") };
  const silent: Record<string, string> = {
    disks: t("Not known: the list of disks did not answer."),
    lvm: t("Not known: LVM did not answer."),
    zfs: t("Not known: ZFS did not answer."),
    filesystems: t("Not known: the list of filesystems did not answer."),
    guests: t("Not known: which guest a volume belongs to."),
  };
  const names: Record<Part["key"], string> = {
    written: t("Written"), empty: t("Assigned"), kept: t("Kept back by the filesystem"), free: t("Free"),
  };

  const facts = (b: Block): string[] => {
    const { kind, size, used, assigned, free } = b;
    const out = [known(size) ? t("Size: {size}", { size: bytes(size) }) : b.shared_free || kind === "network" ? "" : t("Size: not known")];
    if (["pool", "volume", "filesystem"].includes(kind))
      out.push(known(used) ? t("Written: {size}", { size: bytes(used) }) : t("Written: not known"));
    if (kind === "volume" && known(size) && known(used) && size > used) out.push(t("Assigned, not written: {size}", { size: bytes(size - used) }));
    if (kind === "filesystem" && known(free)) out.push(t("Free: {size}", { size: bytes(free) }));
    if (kind === "group" && known(assigned)) out.push(t("Assigned: {size}", { size: bytes(assigned) }));
    if (kind === "pool" && known(assigned))
      out.push(known(size) && assigned > size
        ? t("Handed out to volumes, more than it holds: {size}", { size: bytes(assigned) })
        : t("Handed out to volumes: {size}", { size: bytes(assigned) }));
    if (kind === "group" && known(size) && known(assigned)) out.push(t("Not assigned: {size}", { size: bytes(size - assigned) }));
    if (kind === "pool" && known(free)) out.push(t("Free: {size}", { size: bytes(free) }));
    if (known(b.metadata_percent)) out.push(t("Metadata: {percent} % used", { percent: Math.round(b.metadata_percent) }));
    if (b.shared_free) out.push(t("Shares the free space of its pool"));
    if (b.holds?.length) out.push(t("Holds: {what}", { what: b.holds.map((h) => holds[h] ?? h).join(", ") }));
    if (b.guest) out.push(b.guest.name ? t("Disk of {name} ({id})", { name: b.guest.name, id: b.guest.id }) : t("Disk of guest {id}", { id: b.guest.id }));
    const also = b.on.slice(1).map((id) => byId.get(id)?.name).filter(Boolean);
    if (also.length) out.push(t("Also lies on: {names}", { names: also.join(", ") }));
    return out.filter(Boolean);
  };

  const tree = (id: string, items: Block[]) => (
    <List id={id} name={title} items={items} idOf={(b) => keys.get(b.id)!} nameOf={(b) => b.name || kinds[b.kind]} empty={t("No disks found.")}>
      {(b) => {
        const parts = partsOf(b).filter((p) => p.bytes > 0);
        const lies = under.get(b.id);
        return (
          <div className="storage-block small">
            <div className="storage-head">
              {b.name && <b>{b.name}</b>}
              <span className="muted">{kinds[b.kind]}{b.fstype ? ` · ${b.fstype}` : ""}</span>
              {b.level === "low" && <State tone="warn">{t("Little space left")}</State>}
              {b.health && b.health !== "ONLINE" && <State tone="bad">{t("State: {state}", { state: b.health })}</State>}
            </div>
            {parts.length > 0 && (
              <div className="storage-bar" aria-hidden="true" style={{ width: `${Math.max(12, ((b.size ?? 0) / largest) * 100)}%` }}>
                {parts.map((p) => <span key={p.key} className={`storage-${p.key}`} style={{ flexGrow: p.bytes / b.size! }} title={`${names[p.key]}: ${bytes(p.bytes)}`} />)}
              </div>
            )}
            <span className="muted storage-facts">{facts(b).join(" · ")}</span>
            {lies && <div className="storage-on">{tree(`${id}/${keys.get(b.id)}/on`, lies)}</div>}
          </div>
        );
      }}
    </List>
  );

  const present = new Set(all.flatMap((b) => partsOf(b).filter((p) => p.bytes > 0).map((p) => p.key)));
  return (
    <>
      {data.unknown.map((u) => (
        <Text key={u.source} id={`host/storage/silent-${u.source}`} name={title}>{silent[u.source] ?? u.source}</Text>
      ))}
      {data.truncated && <Text id="host/storage/truncated" name={title}>{t("Not everything is listed: there is more than fits here.")}</Text>}
      {present.size > 0 && (
        <div className="storage-legend small muted" aria-hidden="true">
          {(Object.keys(names) as Part["key"][]).filter((key) => present.has(key)).map((key) => <span key={key}><i className={`storage-${key}`} />{names[key]}</span>)}
        </div>
      )}
      {tree("host/storage/blocks", under.get(null) ?? [])}
    </>
  );
}
