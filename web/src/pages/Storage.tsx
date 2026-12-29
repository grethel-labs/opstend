// Storage outside the fleet: where copies of backups go, drawn and listed, which locations
// every backup is copied to, what is there, and how long old copies are kept.
import { useState } from "react";
import { Copy } from "../components/Copy";
import { HeldBack } from "../components/HeldBack";
import { Loading } from "../components/Loading";
import { Button, Section } from "../elements";
import { useCan, useData, useT } from "../lib";
import { Note, type Location, type State } from "./storage/common";
import { Applications, Copies } from "./storage/Copies";
import { LocationForm } from "./storage/LocationForm";
import { Locations } from "./storage/Locations";
import { OldCopy } from "./storage/OldCopy";
import { Rules } from "./storage/Rules";
import { Way } from "./storage/Way";

export { EMPTY, NO_SECRETS, whereIs, type Kind, type StorageSecrets, type Target } from "./storage/common";
export { StorageFields } from "./storage/StorageFields";

/** Storage locations, the backup targets among them, and where each backup has been copied. */
export function StorageSettings() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload, error } = useData<State>(isAdmin ? "/api/storage" : null, ["job", "tick"]);
  const [form, setForm] = useState<"new" | Location | null>(null);
  const [made, setMade] = useState<string | null>(null);
  if (!isAdmin) return <Note id="storage/only-admins" tone="info">{t("Only administrators can manage backups outside the fleet.")}</Note>;
  if (error && !data) return <Note id="storage/load-error" alert>{error}</Note>;
  if (!data) return <Loading />;
  const names = Object.fromEntries(data.locations.map((l) => [l.id, l.name]));
  const some = data.locations.length > 0;
  return (
    <>
      {some && <Section id="storage/way" name={t("Where copies go")}><Way data={data} /></Section>}
      <Section id="storage/locations" name={t("Storage locations")} sub={t("Where copies of your backups can go, encrypted before they leave your machines. Only what is new is sent.")}
        action={!form && <Button id="storage/locations/add" name={t("Add storage")} icon="plus" small look="primary" effect="look" onPress={() => setForm("new")} />}>
        <div className="stack">
          <HeldBack id="storage/locations/held" held={data.held} />
          {made && (
            <div className="stack" data-testid="new-repository-password">
              <Note id="storage/locations/made">{t("This is the password of the new repository. It is shown only now. Keep it with your recovery code: with it, the copies can be read even without OpsTend.")}</Note>
              <Copy value={made} label={t("Repository password")} />
              <div><Button id="storage/locations/saved-it" name={t("I have saved it")} look="primary" effect="look" onPress={() => setMade(null)} /></div>
            </div>
          )}
          {!some && !form && <Note id="storage/locations/none">{t("Backups only exist on your own machines. If they are all lost, so are the backups.")}</Note>}
          {form && <LocationForm key={form === "new" ? "new" : form.id} current={form === "new" ? null : form} onCancel={() => setForm(null)} onSaved={(password) => { setForm(null); if (password) setMade(password); reload(); }} />}
          {some && !form && !made && <Locations data={data} reload={reload} onEdit={setForm} />}
        </div>
      </Section>
      {some && <Rules data={data} names={names} reload={reload} />}
      {some && <Applications data={data} />}
      {some && <Copies targets={data.rules.backup_targets.map((x) => ({ id: x.location, name: names[x.location] ?? x.location }))} />}
      <OldCopy />
    </>
  );
}
