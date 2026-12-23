// A file from this device, chosen by a person. It looks like a button.
import { useRef } from "react";
import { Sketch } from "../../look/Sketch";
import type { ControlSpec } from "../types";
import { useElement } from "../useElement";
import { buttonClass } from "./Button";
import "./button.css";

type Props = { id: string; name: string; accept: string; onFile: (file: File) => void; disabled?: string | false };

export function FilePick({ id, name, accept, onFile, disabled = false }: Props) {
  const input = useRef<HTMLInputElement>(null);
  const spec: ControlSpec = {
    id, kind: "button", name, state: disabled ? "off" : undefined, disabled: disabled || undefined,
    actions: [{ name: "choose-file", effect: "draft", by: "person", run: async () => { input.current?.click(); return { ok: true }; } }],
  };
  return (
    <label {...useElement(spec)} className={`${buttonClass("plain")} file-pick`} data-gives="">
      <Sketch shape="box" />
      {name}
      <input ref={input} type="file" accept={accept} disabled={Boolean(disabled)} onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) onFile(file); }} />
    </label>
  );
}
