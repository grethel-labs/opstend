// A way to somewhere else: inside the app (`to`) or outside (`href`, in a new tab).
import type { ReactNode } from "react";
import { Icon } from "../../components/Icon";
import { go, href as inApp } from "../../lib";
import { Sketch } from "../../look/Sketch";
import type { Data, Named } from "../parts/named";
import type { ControlSpec } from "../types";
import { useElement } from "../useElement";
import { buttonClass, type ButtonLook } from "./Button";
import "./button.css";

type Props = Named & Data & ({ to: string; href?: undefined } | { href: string; to?: undefined }) & {
  /** `text` inside a sentence; the others look like a button. */
  look?: "text" | ButtonLook;
  small?: boolean;
  icon?: string;
  /** Before it is followed: close what is open. */
  onOpen?: () => void;
  children?: ReactNode;
};

export function Link({ id, name, to, href, look = "text", small = false, icon, onOpen, children = name, ...data }: Props) {
  const open = async () => {
    onOpen?.();
    if (to !== undefined) go(to);
    else window.open(href, "_blank", "noopener,noreferrer");
    return { ok: true } as const;
  };
  const spec: ControlSpec | null = id === null ? null : { id, kind: "link", name, actions: [{ name: "open", effect: "look", run: open }] };
  const outside = to === undefined ? { href, target: "_blank", rel: "noopener noreferrer" } : { href: inApp(to) };
  return (
    <a {...data} {...useElement(spec)} {...outside} className={look === "text" ? "text-link" : buttonClass(look, small)} data-gives={look === "text" ? undefined : ""} onClick={onOpen}>
      {look !== "text" && look !== "quiet" && <Sketch shape="box" />}
      {icon && <Icon name={icon} size={small ? 14 : 16} />}
      {children}
    </a>
  );
}
