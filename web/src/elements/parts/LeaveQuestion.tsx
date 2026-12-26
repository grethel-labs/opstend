// "Leave this page?": asked once when a person goes while something is typed that no job holds
// yet. The app has one; the forms sign in through their save band (../leave.ts).
import { useEffect, useState, useSyncExternalStore } from "react";
import { useT, useTn } from "../../lib";
import { Button } from "../controls/Button";
import { lostAt, onLeave, watchForms } from "../leave";
import { Dialog } from "./Dialog";

const ID = "leave";

export function LeaveQuestion() {
  const t = useT();
  const tn = useTn();
  const [asked, setAsked] = useState<{ to: string; leave: () => void } | null>(null);
  useEffect(() => onLeave((to, leave) => setAsked({ to, leave })), []);
  // Looked at again when a form changes: a job may end, or a value be set back, while it asks.
  const lost = useSyncExternalStore(watchForms, () => (asked ? lostAt(asked.to).map((form) => `${form.count} ${form.summary}`).join("\n") : ""));
  const forms = asked ? lostAt(asked.to) : [];
  const count = forms.reduce((sum, form) => sum + form.count, 0);
  const open = asked !== null && lost !== "";

  // The focus is put on "Stay" by hand: WebKit does not do it when the sheet opens a second time.
  // After the sheet's own effect, which has opened it by now.
  useEffect(() => {
    if (open) document.querySelector<HTMLElement>(`[data-el="${ID}/stay"]`)?.focus();
  }, [open, asked]);

  const stay = () => setAsked(null);
  return (
    <Dialog id={ID} name={t("Leave this page?")} open={open} onClose={stay}
      // Closed, it has no buttons: they are not on the page then.
      footer={open && (
        <>
          <Button id={`${ID}/stay`} name={t("Stay")} effect="look" onPress={stay} />
          <Button id={`${ID}/go`} name={t("Leave and drop them")} look="danger" effect="draft" by="person"
            onPress={() => { setAsked(null); asked.leave(); }} />
        </>
      )}>
      <p>{forms.length === 1 ? forms[0].summary : tn("{count} change, not saved", "{count} changes, not saved", count)}</p>
      <p>{t("If you leave, what you typed here is dropped.")}</p>
    </Dialog>
  );
}
