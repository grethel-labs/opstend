// What stands around every page: the navigation that fits the room, the line above, the page.
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Button, Dialog, Link, NavLink, useTurns } from "../elements";
import { useT, useTn } from "../lib";
import { enter } from "../look/motion";
import { currentArea, room, split, type Area, type Room } from "../look/nav";
import { Sketch } from "../look/Sketch";
import "./frame.css";

type Props = {
  all: Area[];
  path: string;
  /** How many decisions wait at Operations. */
  waiting?: number;
  /** What stands in the line above. */
  top?: ReactNode;
  /** What belongs to the app as a whole: below the areas, or under "More". */
  foot?: ReactNode;
  children: ReactNode;
};

const look = () => room(window.innerWidth, window.innerHeight);

function useRoom(): Room {
  const [there, setThere] = useState(look);
  useEffect(() => {
    const onResize = () => setThere((before) => {
      const now = look();
      return JSON.stringify(now) === JSON.stringify(before) ? before : now;
    });
    onResize();
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  return there;
}

export function Frame({ all, path, waiting = 0, top, foot, children }: Props) {
  const t = useT();
  const tn = useTn();
  const there = useRoom();
  const [more, setMore] = useState(false);
  const { shown, more: rest } = split(all, there);
  const current = currentArea(all, path);
  const full = there.kind === "full";

  const main = useRef<HTMLElement>(null);
  useTurns(main, path, window.location.hash);
  const before = useRef(path);
  useLayoutEffect(() => {
    if (before.current === path) return;
    before.current = path;
    enter(main.current!, "page");
  }, [path]);

  const entry = (area: Area, short: boolean) => (
    <NavLink key={area.id} id={`nav/${area.id}`} name={area.name} short={short ? area.short : undefined} to={area.path} icon={area.icon} current={area === current}
      waiting={area.id === "operations" && waiting ? { count: waiting, words: tn("{count} decision waits", "{count} decisions wait", waiting) } : undefined} onOpen={() => setMore(false)} />
  );
  const groups = (list: Area[]) => [...new Set(list.map((area) => area.group))].map((group) => (
    <div key={group ?? ""} className="nav-group">
      {group && <h3>{group}</h3>}
      {list.filter((area) => area.group === group).map((area) => entry(area, false))}
    </div>
  ));
  const brand = <span className="brand"><Link id="brand" name="OpsTend" to="/"><Logo /><b className={full ? undefined : "sr-only"}>OpsTend</b></Link></span>;
  const short = (
    <>
      {shown.map((area) => entry(area, true))}
      {rest.length > 0 && <Button id="nav/more" name={t("More")} effect="look" look="quiet" icon="menu" onPress={() => setMore(true)} data-holds-current={current && rest.includes(current) ? "" : undefined} />}
    </>
  );

  return (
    <div className="shell" data-room={there.kind}>
      {full && (
        <nav className="nav" aria-label={t("Main navigation")}>
          <Sketch shape="side" />
          {brand}
          <div className="nav-areas">{groups(shown)}</div>
          {foot && <div className="foot">{foot}</div>}
        </nav>
      )}
      {there.kind === "narrow" && (
        <nav className="nav narrow" aria-label={t("Quick navigation")} style={{ "--row": `${there.row}px` } as object}>
          <Sketch shape="side" />
          {brand}
          <div className="nav-areas">{short}</div>
        </nav>
      )}
      <div className="main">
        {(top || there.kind === "bar") && <header className="top"><Sketch shape="row" />{there.kind === "bar" && brand}{top}</header>}
        <main className="content" id="main" ref={main}>{children}</main>
      </div>
      {there.kind === "bar" && (
        <nav className="tabbar" aria-label={t("Quick navigation")} style={{ gridTemplateColumns: `repeat(${shown.length + (rest.length ? 1 : 0)}, minmax(0, 1fr))` }}>
          <Sketch shape="top" />
          {short}
        </nav>
      )}
      <Dialog id="more" name={t("All other areas")} open={more && !full} onClose={() => setMore(false)}
        // closed, it holds nothing that could be found or pressed
        footer={more && <Button id="more/close" name={t("Close")} effect="look" onPress={() => setMore(false)} />}>
        {more && <>{groups(rest)}{foot && <div className="foot">{foot}</div>}</>}
      </Dialog>
    </div>
  );
}

/** Two trays and the way back between them, in the ink of the page. */
const Logo = () => (
  <svg className="logo" viewBox="8 12 48 40" width="40" height="33" aria-hidden="true">
    <path d="M36 21h8l9 9v6l-8 8h-8m6-7-7 7 7 7" fill="none" stroke="var(--look-accent)" strokeWidth="4" strokeLinecap="round" strokeLinejoin="round" />
    <path d="M10 15h28l4 4v8H10zm0 23h22v12H10z" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinejoin="round" />
    <path d="M16 21h3m-3 23h3" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
  </svg>
);
