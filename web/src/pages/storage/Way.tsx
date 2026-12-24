// Where copies go, drawn: from the machines of the fleet to the storage outside it.
import { useT, useTn } from "../../lib";
import { Flow, type Thing } from "../../look/drawings";
import { freeShare, LOW_SPACE, type State } from "./common";

export function Way({ data }: { data: State }) {
  const t = useT();
  const tn = useTn();
  const targets = data.rules.backup_targets
    .map((x) => data.locations.find((l) => l.id === x.location))
    .filter((l) => l !== undefined);
  const things: Thing[] = targets.map((l, i) => {
    const bad = l.needs_sign_in || l.checked.ok === false;
    const low = (freeShare(l.checked) ?? 1) < LOW_SPACE;
    const state = bad ? { tone: "bad" as const, word: l.needs_sign_in ? t("Needs a new sign-in") : t("Not reached") }
      : low ? { tone: "warn" as const, word: t("Nearly full") }
        : l.checked.ok ? { tone: "ok" as const, word: t("Reached") } : { tone: "plain" as const, word: t("Not tested yet") };
    return { key: l.id, name: l.name, note: t("Backup target {place}", { place: i + 1 }), state };
  });
  const apps = data.applications.length;
  const source: Thing = { key: "fleet", name: t("Your machines"), note: tn("{count} application keeps data", "{count} applications keep data", apps) };
  const label = things.length
    ? t("Every backup goes, encrypted, from your machines to: {names}.", { names: things.map((x) => x.name).join(", ") })
    : t("No backup goes outside the fleet.");
  const nowhere: Thing = { key: "nowhere", name: t("Outside the fleet"), note: t("No backup goes there yet."), state: { tone: "warn", word: t("Empty") } };
  return <div className="storage-way"><Flow label={label} stages={[{ things: [source] }, { by: t("encrypted copies"), things: things.length ? things : [nowhere] }]} /></div>;
}
