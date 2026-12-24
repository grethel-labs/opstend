// Adding or changing a storage location; saving tests it from the machines and refuses one
// that fails.
import { useState, type FormEvent } from "react";
import { api } from "../../api";
import { Button, Field, Switch, Text, type ActionResult } from "../../elements";
import { useT } from "../../lib";
import { ConfirmYourself } from "../Users";
import { EMPTY, KEYS, NO_SECRETS, needs, Note, sayings, useConfirmation, type Kind, type Location, type StorageSecrets, type Target } from "./common";
import { StorageFields } from "./StorageFields";

export function LocationForm({ current, onCancel, onSaved }: { current: Location | null; onCancel: () => void; onSaved: (password: string | null) => void }) {
  const t = useT();
  const [name, setName] = useState(current?.name ?? "");
  const [target, setTarget] = useState<Target>(current ? { ...EMPTY, ...current.target, kind: current.kind } : EMPTY);
  const [secret, setSecret] = useState<StorageSecrets>(NO_SECRETS);
  const [appendOnly, setAppendOnly] = useState(current?.append_only ?? false);
  const [backupTarget, setBackupTarget] = useState(true);
  const [code, setCode] = useState(false);
  const [ownPassword, setOwnPassword] = useState(!!current?.own_repository_key);
  const { mine, setMine, missing } = useConfirmation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function save(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    const settings: Record<string, unknown> = {};
    for (const k of KEYS[target.kind as Kind]) if (target[k] !== "" && target[k] !== undefined) settings[k] = target[k];
    const given = Object.fromEntries(Object.entries(secret).filter(([, v]) => v));
    try {
      const body = { your_password: mine, name: name.trim(), kind: target.kind, target: settings, append_only: appendOnly, backup_target: backupTarget, secrets: given };
      const done = current
        ? await api.put<{ password: string | null }>(`/api/storage/locations/${current.id}`, body)
        : await api.post<{ password: string | null }>("/api/storage/locations", body);
      onSaved(done.password);
      return { ok: true };
    } catch (err) {
      const said = sayings(err);
      if (needs(err) === "code") setCode(true);
      if (needs(err) === "password") setOwnPassword(true);
      setError(said);
      setBusy(false);
      return { ok: false, reason: said };
    }
  }
  const off = missing || (!name.trim() && t("Enter a name first."));
  return (
    <form className="stack" onSubmit={(e: FormEvent) => { e.preventDefault(); if (!off && !busy) void save(); }}>
      {error && <Note id="storage/form/error" alert>{error}</Note>}
      <Field id="storage/form/name" name={t("Name")} field="storage-name" placeholder={t("NAS at the first site")} value={name} onChange={setName} />
      <StorageFields target={target} onTarget={setTarget} secret={secret} onSecret={setSecret} unchanged={!!current} needCode={code} fixedKind={!!current} />
      {target.kind === "s3" && <Text id="storage/form/s3-advice" name={t("Advice")} quiet>{t("Safest: a key that may not delete, and object lock on the bucket. Then even somebody who takes over a node cannot destroy older copies.")}</Text>}
      <Switch id="storage/form/append-only" name={t("This storage refuses deleting.")} field="storage-append_only" on={appendOnly} onChange={setAppendOnly} />
      <Text id="storage/form/append-only-means" name={t("What refusing means")} quiet>{t("OpsTend then never thins out its copies; how long they stay is up to the server.")}</Text>
      {!current && <Switch id="storage/form/backup-target" name={t("Copy the backups of all applications here")} field="storage-backup_target" on={backupTarget} onChange={setBackupTarget} />}
      {ownPassword && (
        <Field id="storage/form/repository-password" name={t("Password of the repository that is already there")} field="storage-password" type="password" autoComplete="off"
          placeholder={current ? t("unchanged") : ""} value={secret.password} onChange={(password) => setSecret({ ...secret, password })} />
      )}
      <ConfirmYourself id="storage/form/confirm" name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div className="row">
        <Button id="storage/form/save" name={t("Check and save")} look="primary" effect="change" by="person" call={current ? "PUT /api/storage/locations/{}" : "POST /api/storage/locations"} submit busy={busy} disabled={off} onPress={save}>
          {busy ? t("Trying the storage …") : t("Check and save")}
        </Button>
        <Button id="storage/form/cancel" name={t("Cancel")} look="quiet" effect="look" onPress={onCancel} />
      </div>
    </form>
  );
}

