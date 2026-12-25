// "Leave this page?": asked once when a person goes while something is typed and not saved. Put
// it next to the SaveBand of a form and give it the same number.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useT } from "../../lib";
import { Button } from "../controls/Button";
import { holdAddress } from "../leave";
import { Dialog } from "./Dialog";

type Props = {
  id: string;
  /** How many values would be lost; without any, nobody is asked. */
  count: number;
  /** The count in words, as the band says it. */
  summary: string;
  /** Whether what is typed is still there at this address (a hash, "#/…"). */
  stays: (hash: string) => boolean;
};

export function LeaveGuard({ id, count, summary, stays }: Props) {
  const t = useT();
  const [leave, setLeave] = useState<(() => void) | null>(null);
  const latest = useRef(stays);
  latest.current = stays;
  const holds = count > 0;

  useLayoutEffect(() => {
    if (!holds) return;
    const release = holdAddress((hash) => latest.current(hash), (go) => setLeave(() => go));
    // Reload and close: only the browser's own question, it shows no words of a page.
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    addEventListener("beforeunload", warn);
    return () => {
      release();
      removeEventListener("beforeunload", warn);
      setLeave(null);
    };
  }, [holds]);

  // The focus is put on "Stay" by hand: WebKit does not do it when the sheet opens a second time.
  // After the sheet's own effect, which has opened it by now.
  useEffect(() => {
    if (leave) document.querySelector<HTMLElement>(`[data-el="${id}/stay"]`)?.focus();
  }, [leave, id]);

  const stay = () => setLeave(null);
  return (
    <Dialog id={id} name={t("Leave this page?")} open={holds && leave !== null} onClose={stay}
      // Closed, it has no buttons: they are not on the page then.
      footer={holds && leave !== null && (
        <>
          <Button id={`${id}/stay`} name={t("Stay")} effect="look" onPress={stay} />
          <Button id={`${id}/go`} name={t("Leave and drop them")} look="danger" effect="draft" by="person"
            onPress={() => { setLeave(null); leave(); }} />
        </>
      )}>
      <p>{summary}</p>
      <p>{t("If you leave, what you typed here is dropped.")}</p>
    </Dialog>
  );
}
