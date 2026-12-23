// What waits for a person, on top of the applications page, as a yellow note.
import { useState } from "react";
import { Button, Link, List, Section } from "../elements";
import { useT } from "../lib";
import { needs, type Need } from "./needs";
import { programPath } from "./routes";
import { useInstanceState } from "./instanceState";
import type { Program } from "./types";

/** How many entries a phone shows before "Show all". */
const SHORT = 3;

type Item = { key: string; program: Program; need: Need };

export function Waiting({ programs }: { programs: Program[] }) {
  const t = useT();
  const instanceState = useInstanceState();
  const [all, setAll] = useState(false);
  const items: Item[] = programs.flatMap((program) => needs(program).map((need, i) => ({
    key: `${program.id}-${need.kind}-${"instance" in need ? need.instance.workload : i}`, program, need,
  })));
  if (items.length === 0) return null;
  const say = ({ need }: Item) =>
    need.kind === "version" ? (need.status === "waits" ? t("Version {version} waits for an administrator", { version: need.version }) : t("Version {version} tested, waits for approval", { version: need.version }))
      : need.kind === "takeover" ? t("{version} waits for you", { version: need.version })
      : need.kind === "approval" ? t("Waits for approval")
      : instanceState(need.instance).label ?? t("Not started");
  return (
    <Section id="waiting" name={t("Waits for you")} data-testid="shop-waiting" data-shop="waiting" data-waits="" data-all={all ? "" : undefined} flush>
      <List id="waiting/items" name={t("Waits for you")} items={items} idOf={(x) => x.key} nameOf={(x) => `${x.program.name}: ${say(x)}`}>
        {(x) => (
          <div className="waiting-row">
            <span><b>{x.program.name}</b> <span className="muted">{say(x)}</span></span>
            {x.need.kind === "approval" || x.need.kind === "not-started"
              ? <Link id={`waiting/items/${x.key}/job`} name={t("Open the job")} to={`/jobs/${x.need.job.id}`} small look="plain" />
              : <Link id={`waiting/items/${x.key}/open`} name={t("Open")} to={programPath(x.program.id)} small look="plain" />}
          </div>
        )}
      </List>
      {items.length > SHORT && (
        <div className="waiting-all"><Button id="waiting/all" name={all ? t("Show fewer") : t("Show all {count}", { count: items.length })} small look="quiet" effect="look" onPress={() => setAll(!all)} /></div>
      )}
    </Section>
  );
}
