// Where the values act: from what they come from, into which service of the application, and as
// what. Drawn from the same values as the rows below it.
import { Section } from "../elements";
import { useT, useTn } from "../lib";
import { Flow, type Thing } from "../look/drawings";
import { useOriginLabel } from "./ConfigRow";
import type { ConfigBlock, Origin } from "./types";

export function Where({ application, blocks }: { application: string; blocks: ConfigBlock[] }) {
  const t = useT();
  const tn = useTn();
  const originLabel = useOriginLabel();
  const acting = blocks.flatMap((b) => b.items.filter((item) => item.targets.length > 0).map((item) => ({ item, id: `config/${b.kind}/${item.name}` })));
  if (acting.length === 0) return null;

  const origins = new Map<Origin, number>();
  // A target without a service goes to all of them.
  const services = new Map<string, { names: string[]; first: string }>();
  for (const { item, id } of acting) {
    origins.set(item.origin, (origins.get(item.origin) ?? 0) + 1);
    for (const x of item.targets) {
      const key = x.service ?? "";
      const at = services.get(key) ?? { names: [], first: id };
      if (!at.names.includes(x.name)) at.names.push(x.name);
      services.set(key, at);
    }
  }
  const sources: Thing[] = [...origins].map(([origin, count]) => ({ key: origin, name: originLabel(origin), note: tn("{count} value", "{count} values", count) }));
  const into: Thing[] = [...services].map(([service, { names, first }]) => {
    const name = service ? t("service {name}", { name: service }) : t("all services");
    const note = names.length > 4 ? t("{names} (more: {count})", { names: names.slice(0, 3).join(", "), count: names.length - 3 }) : names.join(", ");
    return { key: service || "all", name, note, to: { id: `config/where/${service || "all"}`, path: `/apps/${encodeURIComponent(application)}?tab=config&el=${first}` } };
  });
  const sentence = [...sources, ...into].map((thing) => `${thing.name}: ${thing.note}`).join(". ");
  return (
    <Section id="config/where" name={t("Where the values go")}>
      <div className="cfg-where">
        <Flow label={sentence} stages={[{ things: sources }, { things: into, by: t("goes into") }]} />
      </div>
    </Section>
  );
}
