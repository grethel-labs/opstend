// A sheet over the page: one question, one preview. In the middle of a PC, from below on a
// phone. The browser's own dialog keeps the focus inside and closes it with Escape.
import { useCallback, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { enter, leave } from "../../look/motion";
import { Sketch } from "../../look/Sketch";
import { useElement } from "../useElement";
import { Within, type Named } from "./named";
import "./dialog.css";

type Props = Named & {
  open: boolean;
  /** The person wants it closed; whoever opened it sets `open` to false. */
  onClose: () => void;
  /** What stands in the heading; the name unless given. */
  title?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
};

export function Dialog({ id, name, open, onClose, title = name, children, footer }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const [there, setThere] = useState(open);
  // While it goes out it shows what it showed: its owner has often forgotten that already.
  const last = useRef({ title, children, footer });
  if (open) last.current = { title, children, footer };
  const going = there && !open;
  const show = going ? last.current : { title, children, footer };
  const el = useElement(id === null || !(open || going) ? null : { id, kind: "dialog", name });

  const enters = el.ref;
  const attach = useCallback((node: HTMLDialogElement | null) => { ref.current = node; return enters?.(node); }, [enters]);

  useLayoutEffect(() => {
    const dialog = ref.current!;
    if (open) {
      setThere(true);
      delete dialog.dataset.leave;
      if (dialog.open) return undefined;
      dialog.showModal();
      enter(dialog, "sheet");
      return undefined;
    }
    if (!dialog.open) return undefined;
    let current = true;
    // Closed at once, so that the page and the next sheet take keys and clicks; what is still
    // seen going out is a picture.
    const out = leave(dialog);
    dialog.close();
    void out.then(() => {
      if (!current) return;
      delete dialog.dataset.leave;
      setThere(false);
    });
    return () => { current = false; };
  }, [open]);

  return (
    <dialog {...el} ref={attach} className="dlg" aria-labelledby={titleId} inert={!open} aria-hidden={!open || undefined}
      onCancel={(e) => { if (e.target === e.currentTarget) { e.preventDefault(); onClose(); } }}
      // told a moment later: by then it may be open again
      onClose={(e) => { if (open && !e.currentTarget.open && e.target === e.currentTarget) onClose(); }}>
      <Sketch shape="box" />
      <Within of={id}>
        <header><h2 id={titleId}>{show.title}</h2></header>
        <div className="body">{show.children}</div>
        {show.footer && <footer>{show.footer}</footer>}
      </Within>
    </dialog>
  );
}
