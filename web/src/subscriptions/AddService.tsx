import { useState } from "react";
import { api } from "../api";
import { Dialog } from "../components/ui";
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
  async function add() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/subscriptions/services", {
        id: theId, name: name.trim(), category: cat,
        domains: domains.split(/[\s,]+/).map((d) => d.trim()).filter(Boolean), fields: FIELDS.filter((f) => fields.includes(f)),
      });
      await onAdded(theId);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog open onClose={onClose} title={t("Add a service")}
      footer={<><button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
        <button type="button" className="btn primary" disabled={busy || !name.trim() || !theId || fields.length === 0} onClick={() => void add()}>{t("Add")}</button></>}>
      <div className="stack">
        <label className="lbl">{t("Name")}<input className="field" name="service-name" value={name} onChange={(e) => setName(e.target.value)} /></label>
        <label className="lbl">{t("Id")}
          <input className="field mono" name="service-id" aria-describedby="sub-add-id-help" value={theId} onChange={(e) => setId(e.target.value)} /></label>
        <span id="sub-add-id-help" className="help">{t("Lower case letters, digits and dashes; it never changes.")}</span>
        <label className="lbl">{t("Category")}
          <select className="field" name="service-category" value={cat} onChange={(e) => setCat(e.target.value)}>
            {categories.map((c) => <option key={c} value={c}>{category(c)}</option>)}
          </select></label>
        <label className="lbl">{t("Addresses it signs in at")}
          <input className="field" name="service-domains" aria-describedby="sub-add-domains-help" value={domains} onChange={(e) => setDomains(e.target.value)} /></label>
        <span id="sub-add-domains-help" className="help">{t("Like example.com, separated by commas. A password manager's entry is found by them.")}</span>
        <fieldset className="bare stack">
          <legend className="lbl">{t("Fields")}</legend>
          <div className="row">{FIELDS.map((f) => (
            <label key={f} className="row small"><input type="checkbox" checked={fields.includes(f)} onChange={(e) => setFields(e.target.checked ? [...fields, f] : fields.filter((x) => x !== f))} />{field(f)}</label>
          ))}</div>
        </fieldset>
        {error && <div className="banner warn" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}
