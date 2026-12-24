import { useState } from "react";
import { api } from "../api";
import { Button, Choice, Dialog, Field, Switch, type ActionResult } from "../elements";
import { useT } from "../lib";
import { slug } from "./model";
import { useCategoryLabel, useFieldLabel } from "./labels";

const FIELDS = ["username", "password", "api_key", "client_id", "client_secret", "token", "totp", "profile"];

/** A service this fleet adds to the shipped list: name, id (never changes), category, domains, fields. */
export function AddService({ categories, onClose, onAdded }: { categories: string[]; onClose: () => void; onAdded: (id: string) => Promise<void> }) {
  const t = useT();
  const category = useCategoryLabel();
  const field = useFieldLabel();
  const [name, setName] = useState("");
  const [id, setId] = useState<string | null>(null); // null: made from the name
  const [cat, setCat] = useState("other");
  const [domains, setDomains] = useState("");
  const [fields, setFields] = useState<string[]>(["username", "password"]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const theId = id ?? slug(name);
  async function add(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/subscriptions/services", {
        id: theId, name: name.trim(), category: cat,
        domains: domains.split(/[\s,]+/).map((d) => d.trim()).filter(Boolean), fields: FIELDS.filter((f) => fields.includes(f)),
      });
      await onAdded(theId);
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog id="subscriptions/add" name={t("Add a service")} open onClose={onClose}
      footer={<><Button id="subscriptions/add/cancel" name={t("Cancel")} effect="look" onPress={onClose} />
        <Button id="subscriptions/add/add" name={t("Add")} look="primary" effect="change" by="person" call="POST /api/subscriptions/services" busy={busy}
          disabled={!name.trim() ? t("Give it a name.") : !theId ? t("Give it an id.") : fields.length === 0 && t("Give at least one field.")} onPress={add} /></>}>
      <div className="stack">
        <Field id="subscriptions/add/name" name={t("Name")} field="service-name" value={name} onChange={setName} />
        <Field id="subscriptions/add/id" name={t("Id")} field="service-id" mono value={theId} onChange={setId} help={t("Lower case letters, digits and dashes; it never changes.")} />
        <Choice id="subscriptions/add/category" name={t("Category")} field="service-category" value={cat} onChange={setCat} options={categories.map((c) => ({ value: c, name: category(c) }))} />
        <Field id="subscriptions/add/domains" name={t("Addresses it signs in at")} field="service-domains" value={domains} onChange={setDomains}
          help={t("Like example.com, separated by commas. A password manager's entry is found by them.")} />
        <div className="stack" role="group" aria-label={t("Fields")}>
          <b className="small">{t("Fields")}</b>
          <div className="sub-checks">{FIELDS.map((f) => (
            <Switch key={f} id={`subscriptions/add/field/${f}`} name={field(f)} on={fields.includes(f)} onChange={(on) => setFields((now) => (on ? [...now, f] : now.filter((x) => x !== f)))} />
          ))}</div>
        </div>
        {error && <div className="banner warn" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}
