import { useState } from "react";
import { api } from "../api";
import { Card, Dialog, Loading, Pill } from "../components/ui";
import { Icon } from "../components/Icon";
import { useCan, useData, useSession, useT } from "../lib";

type Role = "viewer" | "operator" | "admin";
type User = { id: string; name: string; role: Role; second_factor: boolean; created_at: string | null };
type Edit = { user: User | null; username: string; password: string; role: Role; removeFactor: boolean; remove: boolean };

export function useRoleWords() {
  const t = useT();
  return {
    viewer: { name: t("Viewer"), help: t("Sees everything, changes nothing.") },
    operator: { name: t("Operator"), help: t("Also changes systems and approves jobs.") },
    admin: { name: t("Administrator"), help: t("Also manages accounts, the cluster, settings and consoles.") },
  };
}

/** The people who may use this OpsTend. */
export function Users() {
  const t = useT();
  const words = useRoleWords();
  const isAdmin = useCan("admin");
  const { session } = useSession();
  const { data, reload } = useData<User[]>(isAdmin ? "/api/users" : null, []);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [mine, setMine] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!isAdmin) return <div className="banner">{t("Only administrators can manage accounts.")}</div>;
  if (!data) return <Loading />;
  const open = (user: User | null, remove = false) => {
    setError(null);
    setMine("");
    setEdit({ user, username: "", password: "", role: user?.role ?? "viewer", removeFactor: false, remove });
  };

  async function submit() {
    if (!edit) return;
    setError(null);
    const confirmed = { your_password: mine };
    try {
      if (!edit.user) await api.post("/api/users", { ...confirmed, username: edit.username, password: edit.password, role: edit.role });
      else if (edit.remove) await api.post(`/api/users/${edit.user.id}/remove`, confirmed);
      else await api.put(`/api/users/${edit.user.id}`, { ...confirmed, role: edit.role, password: edit.password || null, remove_second_factor: edit.removeFactor });
      setEdit(null);
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }

  const title = !edit ? "" : !edit.user ? t("Add an account") : edit.remove ? t("Remove {name}", { name: edit.user.name }) : t("Change {name}", { name: edit.user.name });
  return (
    <>
      <Card title={t("Accounts")} sub={t("Everyone signs in with their own account; the log shows who did what.")} flush
        action={<button className="btn small primary" onClick={() => open(null)}><Icon name="plus" size={14} />{t("Add an account")}</button>}>
        {data.map((u) => (
          <div key={u.id} className="item">
            <div className="row between">
              <span><b>{u.name}</b> <span className="muted small">· {words[u.role].name}</span> {u.second_factor && <Pill state="ok">{t("Second factor")}</Pill>}</span>
              <span className="row">
                <button className="btn small" onClick={() => open(u)}>{t("Change")}</button>
                {u.id !== session.user && <button className="btn small ghost" onClick={() => open(u, true)}>{t("Remove")}</button>}
              </span>
            </div>
          </div>
        ))}
      </Card>
      {edit && (
        <Dialog open onClose={() => setEdit(null)} title={title}
          footer={<><button className="btn" onClick={() => setEdit(null)}>{t("Cancel")}</button>
            <button className={edit.remove ? "btn danger" : "btn primary"} onClick={submit}>{edit.remove ? t("Remove") : t("Save")}</button></>}>
          <div className="stack">
            {error && <div className="banner warn small">{error}</div>}
            {edit.remove && <p className="small">{t("Their sessions and API tokens stop working at once.")}</p>}
            {!edit.user && <label className="lbl">{t("User name")}<input className="field" name="new-user-name" autoComplete="off" value={edit.username} onChange={(e) => setEdit({ ...edit, username: e.target.value })} /></label>}
            {!edit.remove && (
              <>
                <label className="lbl">{edit.user ? t("New password for them (leave empty to keep it)") : t("Password for them")}
                  <span className="help">{t("At least 12 characters. They can change it themselves under Sign-in security.")}</span>
                  <input className="field" type="password" name="new-user-password" autoComplete="new-password" value={edit.password} onChange={(e) => setEdit({ ...edit, password: e.target.value })} /></label>
                <label className="lbl">{t("May")}
                  <select className="field" name="new-user-role" value={edit.role} onChange={(e) => setEdit({ ...edit, role: e.target.value as Role })}>
                    {(["viewer", "operator", "admin"] as const).map((r) => <option key={r} value={r}>{words[r].name}: {words[r].help}</option>)}
                  </select></label>
                {edit.user?.second_factor && <label className="chk"><input type="checkbox" checked={edit.removeFactor} onChange={(e) => setEdit({ ...edit, removeFactor: e.target.checked })} />{t("Remove their second factor (phone lost)")}</label>}
              </>
            )}
            <label className="lbl">{t("Your own password, to confirm")}<input className="field" type="password" name="admin-password" autoComplete="current-password" value={mine} onChange={(e) => setMine(e.target.value)} /></label>
          </div>
        </Dialog>
      )}
    </>
  );
}
