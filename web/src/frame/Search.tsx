// The line above every page: look for a machine, or take what was typed to Zorec.
import { useEffect, useRef, useState, type KeyboardEvent as Key } from "react";
import type { Device, Guest, Host } from "../api";
import { Button, Field, Link } from "../elements";
import { useData, useT } from "../lib";

const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
/** Here the keys belong to the machine that is shown. */
const CONSOLE = ".xterm, .console-panel";

export function Search({ onAsk }: { onAsk: (text: string) => void }) {
  const t = useT();
  const [q, setQ] = useState("");
  const box = useRef<HTMLFormElement>(null);
  const { data: hosts } = useData<Host[]>(q ? "/api/hosts" : null, []);
  const { data: guests } = useData<Guest[]>(q ? "/api/guests" : null, []);
  const { data: net } = useData<{ devices: Device[] }>(q ? "/api/network" : null, []);
  const field = () => box.current!.querySelector("input")!;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "k" || e.shiftKey || e.altKey || !(MAC ? e.metaKey : e.ctrlKey)) return;
      if (e.target instanceof Element && e.target.closest(CONSOLE)) return;
      e.preventDefault();
      field().focus();
      field().select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const needle = q.toLowerCase();
  const hits = !q ? [] : [
    ...(hosts ?? []).filter((h) => `${h.name} ${h.address}`.toLowerCase().includes(needle)).map((h) => ({ kind: "Host", name: h.name, to: `/hosts/${encodeURIComponent(h.id)}` })),
    ...(guests ?? []).filter((g) => `${g.name} ${g.native_id} ${g.nics.flatMap((n) => n.ips).join(" ")}`.toLowerCase().includes(needle)).map((g) => ({ kind: g.kind.toUpperCase(), name: g.name, to: `/guests/${encodeURIComponent(g.id)}` })),
    ...(net?.devices ?? []).filter((d) => `${d.name} ${d.model} ${d.address}`.toLowerCase().includes(needle)).map((d) => ({ kind: d.model, name: d.name, to: `/devices/${encodeURIComponent(d.id)}` })),
  ].slice(0, 10);

  const ask = () => {
    if (!q.trim()) return;
    onAsk(q.trim());
    setQ("");
  };
  /** The arrows go from the field through what was found and back. */
  const onKeys = (e: Key<HTMLFormElement>) => {
    if (e.key === "Escape") {
      setQ("");
      field().focus();
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const stops = [...box.current!.querySelectorAll<HTMLElement>("input, .search-results :is(a, button)")];
    const next = stops[stops.indexOf(document.activeElement as HTMLElement) + (e.key === "ArrowDown" ? 1 : -1)];
    if (!next) return;
    e.preventDefault();
    next.focus();
  };

  return (
    <form ref={box} className="search" role="search" onKeyDown={onKeys} onSubmit={(e) => { e.preventDefault(); ask(); }}>
      <Field id="search" name={t("Search")} type="search" labelHidden value={q} onChange={setQ} placeholder={t("Search host, VM, container, device or address")} autoComplete="off" />
      {!q && <kbd aria-hidden="true">{MAC ? "⌘K" : t("Ctrl+K")}</kbd>}
      {q.trim() && (
        <div className="search-results">
          {hits.map((h) => (
            <Link key={h.to} id={`search${h.to}`} name={h.name} to={h.to} onOpen={() => setQ("")}><b>{h.name}</b> <span className="muted">{h.kind}</span></Link>
          ))}
          <Button id="search/ask" name={t("Ask Zorec: {text}", { text: q.trim() })} effect="look" look="quiet" icon="spark" onPress={ask} />
        </div>
      )}
    </form>
  );
}
