// One area of the app in the navigation: its sign, its name, and what waits there.
import { Icon } from "../../components/Icon";
import { go, href } from "../../lib";
import { Sketch } from "../../look/Sketch";
import { useElement } from "../useElement";
import "./navlink.css";

type Props = {
  id: string;
  /** The name of the area; `short` stands under the sign where room is short. */
  name: string;
  short?: string;
  to: string;
  icon: string;
  current: boolean;
  /** How much waits there, and the same in words. */
  waiting?: { count: number; words: string };
  /** Before it is followed: close what is open. */
  onOpen?: () => void;
};

export function NavLink({ id, name, short, to, icon, current, waiting, onOpen }: Props) {
  const open = async () => {
    onOpen?.();
    go(to);
    return { ok: true } as const;
  };
  return (
    <a {...useElement({ id, kind: "link", name, value: waiting?.words, actions: [{ name: "open", effect: "look", run: open }] })}
      className="navi" href={href(to)} aria-current={current ? "page" : undefined} onClick={onOpen}>
      {current && <Sketch shape="marker" fill="hachure" />}
      <Icon name={icon} size={short ? 22 : 18} />
      <span className="navi-name">{short ?? name}</span>
      {waiting && <><span className="count" aria-hidden="true">{waiting.count}</span><span className="sr-only">, {waiting.words}</span></>}
    </a>
  );
}
