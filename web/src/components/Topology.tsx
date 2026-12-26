import { useCallback, useEffect, useRef, useState } from "react";
import { render } from "@grethel-labs/excaliplant";
import { bindHooks, onHook } from "@grethel-labs/excaliplant/hooks";
import { api } from "../api";
import { Button } from "../elements";
import { isDark, useT } from "../lib";
import { MapNodes, type Hook, type Node } from "./MapNodes";
import { mapTheme } from "./mapTheme";
import "./topology.css";

type Topo = { source: string; hooks: Record<string, Hook> };
type View = { x: number; y: number; k: number };

const MAX_ZOOM = 8;
// The size of the text in the drawing, and the smallest it opens at, in pixels on screen.
const TEXT = 16;
const READABLE = 9;
// The height of the panel on a wide screen: what the drawing needs, at least this, at most this
// share of the window.
const LOW = 320;
const HIGH = 0.75;
const STEP = 1.4;
const PAN_STEP = 60;
const DRAG_SLOP = 4;
const DOUBLE_TAP_MS = 300;
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/**
 * Interactive network map rendered by excaliplant.
 * excaliplant reflows the graph toward `ratio`. On a screen of 700 px and more the panel then
 * takes the height of the drawing; a map too large to be read as a whole opens enlarged.
 */
/** A sign on a button that is read out as its name. */
const Sign = ({ sign, name }: { sign: string; name: string }) => <><span aria-hidden="true">{sign}</span><span className="sr-only">{name}</span></>;

export function Topology({ id, layers, focus, clients = false, ratio = 16 / 9, onSelect }: {
  /** What the map and its nodes are called in the index of the page. */
  id: string; layers: string[]; focus?: string; clients?: boolean; ratio?: number; onSelect?: (hook: Hook | null) => void;
}) {
  const t = useT();
  const host = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  // The nodes of the drawing shown now, and which drawing that is.
  const [drawn, setDrawn] = useState<{ number: number; nodes: Node[] }>({ number: 0, nodes: [] });
  const dark = isDark();
  const canvas = useRef<HTMLDivElement>(null);
  // The view lives in a ref and goes straight to the style: a wheel or a pinch makes dozens of
  // steps a second, and a big map must not render again for each of them.
  const view = useRef<View>({ x: 0, y: 0, k: 1 });
  const actual = useRef(1); // zoom at which one map unit is one screen pixel
  // A large map needs more than eight times the fitted size to be read.
  const most = () => Math.max(MAX_ZOOM, actual.current * 2);

  const apply = useCallback((v: View) => {
    const el = canvas.current;
    const min = Math.min(1, actual.current);
    const k = clamp(v.k, min, most());
    const w = el?.clientWidth ?? 0, h = el?.clientHeight ?? 0;
    // Keep a quarter of the map on screen, so it can not be pushed out of reach.
    const x = clamp(v.x, w * 0.25 - w * k, w * 0.75);
    const y = clamp(v.y, h * 0.25 - h * k, h * 0.75);
    view.current = { x, y, k };
    const inner = el?.firstElementChild as HTMLElement | null;
    if (inner) inner.style.transform = `translate(${x}px, ${y}px) scale(${k})`;
  }, []);
  const zoomAt = useCallback((px: number, py: number, factor: number) => {
    const v = view.current;
    const k = clamp(v.k * factor, Math.min(1, actual.current), most());
    apply({ k, x: px - (px - v.x) * (k / v.k), y: py - (py - v.y) * (k / v.k) });
  }, [apply]);
  const centre = useCallback((factor: number) => {
    const el = canvas.current;
    if (el) zoomAt(el.clientWidth / 2, el.clientHeight / 2, factor);
  }, [zoomAt]);
  const fit = useCallback(() => apply({ x: 0, y: 0, k: 1 }), [apply]);
  const hundred = useCallback(() => {
    const el = canvas.current;
    const k = actual.current;
    if (el) apply({ k, x: (el.clientWidth - el.clientWidth * k) / 2, y: (el.clientHeight - el.clientHeight * k) / 2 });
  }, [apply]);

  /** Open enlarged, with the gateway or else the internet in the middle, and no empty
   * border where there is more of the map. */
  const openAt = useCallback((el: HTMLDivElement, svg: SVGSVGElement, k: number, centre?: Element) => {
    const inner = el.firstElementChild!.getBoundingClientRect(); // fitted: not moved, not scaled
    const all = svg.viewBox.baseVal;
    const unit = Math.min(inner.width / all.width, inner.height / all.height);
    const drawing = { x: (inner.width - all.width * unit) / 2, y: (inner.height - all.height * unit) / 2 };
    const box = centre?.getBoundingClientRect();
    const middle = box
      ? { x: box.x + box.width / 2 - inner.x, y: box.y + box.height / 2 - inner.y }
      : { x: inner.width / 2, y: inner.height / 2 };
    const place = (at: number, start: number, length: number, room: number) =>
      length * k <= room ? (room - length * k) / 2 - start * k
        : clamp(room / 2 - at * k, room - (start + length) * k, -start * k);
    apply({ k, x: place(middle.x, drawing.x, all.width * unit, inner.width), y: place(middle.y, drawing.y, all.height * unit, inner.height) });
  }, [apply]);

  useEffect(() => {
    let cancelled = false;
    let cleanup: (() => void)[] = [];
    setBusy(true);
    const q = new URLSearchParams({ layers: layers.join(","), clients: String(clients), dark: String(dark) });
    if (focus) q.set("focus", focus);
    api.get<Topo>(`/api/network/topology?${q}`)
      .then(async (topo) => {
        const result = await render(topo.source, {
          aspectRatio: ratio,
          ...mapTheme(dark),
        });
        const markup = await result.toSvg({ interactive: true, padding: 16 });
        if (cancelled || !host.current) return;
        host.current.innerHTML = markup;
        const svg = host.current.querySelector("svg");
        if (!svg) return;
        const box = svg.viewBox.baseVal;
        const el = canvas.current;
        // Without these the browser lays the drawing out in the panel at its own size.
        svg.removeAttribute("width");
        svg.removeAttribute("height");
        let enlarge: ((centre: Element | undefined) => void) | undefined;
        if (el && box.width) {
          el.style.aspectRatio = String(ratio);
          const wide = Math.max(1, el.clientWidth - 16);
          // On a phone the whole map is a thumbnail: start at a size that can be read.
          if (el.clientWidth < 700) {
            actual.current = Math.max(box.width / wide, 0.01);
            const k = clamp(actual.current, 1, 2.5);
            apply({ k, x: (el.clientWidth - el.clientWidth * k) / 2, y: (el.clientHeight - el.clientHeight * k) / 2 });
          } else {
            const most = Math.max(LOW, Math.round(window.innerHeight * HIGH));
            const whole = Math.min(wide / box.width, (most - 16) / box.height);
            const scale = Math.max(whole, READABLE / TEXT);
            const high = clamp(Math.ceil(box.height * scale) + 16, LOW, most);
            el.style.aspectRatio = `${el.clientWidth} / ${high}`;
            const fitted = Math.min(wide / box.width, (el.clientHeight - 16) / box.height);
            actual.current = Math.max(1 / fitted, 0.01);
            fit();
            if (scale > whole) enlarge = (centre) => openAt(el, svg, scale / fitted, centre);
          }
        }
        // Its machines can be selected, so it is a group of things, not a picture.
        svg.setAttribute("role", "group");
        svg.setAttribute("aria-label", t("Network map"));
        cleanup.push(bindHooks(svg));
        const nodes = Object.entries(topo.hooks).flatMap(([key, hook]) => {
          const parts = [...svg.querySelectorAll<SVGGElement>(`[data-excaliplant-hook-id="${key}"]`)];
          return parts.length ? [{ key, hook, parts }] : [];
        });
        const of = (kind: string) => nodes.find((n) => n.hook.kind === kind)?.parts[0];
        enlarge?.(of("gateway") ?? of("internet"));
        setDrawn(({ number }) => ({ number: number + 1, nodes }));
        for (const cls of [".host", ".guest", ".switch", ".gateway", ".ap", ".client", ".service", ".internet"]) {
          cleanup.push(onHook(svg, cls, ({ detail }) => {
            if (detail.type !== "click") return;
            onSelect?.(detail.active && detail.id ? topo.hooks[detail.id] ?? null : null);
          }));
        }
        setError(null);
      })
      .catch((e) => !cancelled && setError(String(e.message ?? e)))
      .finally(() => !cancelled && setBusy(false));
    return () => {
      cancelled = true;
      cleanup.forEach((fn) => fn());
      cleanup = [];
    };
  }, [layers.join(","), focus, clients, dark, ratio]);

  // Wheel and trackpad pinch (a wheel with ctrlKey) zoom to the pointer, one pointer drags, two
  // pinch. A drag that moved never counts as a click on a machine.
  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const at = (e: { clientX: number; clientY: number }) => {
      const r = el.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const pts = new Map<number, { x: number; y: number }>();
    let moved = false, dist = 0, lastTap = 0;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1;
      const p = at(e);
      zoomAt(p.x, p.y, Math.exp(-e.deltaY * unit * (e.ctrlKey ? 0.01 : 0.0018)));
    };
    const onDown = (e: PointerEvent) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pts.size === 1) moved = false;
      dist = 0;
    };
    const onMove = (e: PointerEvent) => {
      const p = pts.get(e.pointerId);
      if (!p) return;
      if (pts.size === 1) {
        const dx = e.clientX - p.x, dy = e.clientY - p.y;
        if (!moved && Math.abs(dx) + Math.abs(dy) <= DRAG_SLOP) return;
        moved = true;
        p.x = e.clientX; p.y = e.clientY;
        const v = view.current;
        apply({ ...v, x: v.x + dx, y: v.y + dy });
      } else if (pts.size === 2) {
        p.x = e.clientX; p.y = e.clientY;
        const [a, b] = [...pts.values()];
        const d = Math.hypot(a.x - b.x, a.y - b.y);
        const c = at({ clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2 });
        if (dist) zoomAt(c.x, c.y, d / dist);
        dist = d;
        moved = true;
      }
    };
    const onUp = (e: PointerEvent) => {
      if (!pts.delete(e.pointerId)) return;
      dist = 0;
      // The click that may follow a drag comes right after; then it is forgotten, so a drag
      // that ended outside the map can not swallow a later click.
      if (pts.size === 0) setTimeout(() => { moved = false; }, 0);
      if (e.type === "pointerup" && e.pointerType !== "mouse" && !moved && pts.size === 0) {
        const now = Date.now();
        if (now - lastTap < DOUBLE_TAP_MS) {
          const p = at(e);
          zoomAt(p.x, p.y, 1.6);
          lastTap = 0;
        } else lastTap = now;
      }
    };
    const onDouble = (e: MouseEvent) => {
      const p = at(e);
      zoomAt(p.x, p.y, 1.6);
    };
    // In the capture phase, before the machine's own click handler sees it.
    const onClick = (e: MouseEvent) => {
      if (moved) { e.stopPropagation(); e.preventDefault(); }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.target !== el || e.ctrlKey || e.metaKey || e.altKey) return;
      const v = view.current;
      if (e.key === "+" || e.key === "=") centre(1.3);
      else if (e.key === "-") centre(1 / 1.3);
      else if (e.key === "0") fit();
      else if (e.key === "ArrowLeft") apply({ ...v, x: v.x + PAN_STEP });
      else if (e.key === "ArrowRight") apply({ ...v, x: v.x - PAN_STEP });
      else if (e.key === "ArrowUp") apply({ ...v, y: v.y + PAN_STEP });
      else if (e.key === "ArrowDown") apply({ ...v, y: v.y - PAN_STEP });
      else return;
      e.preventDefault();
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("pointerdown", onDown);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    el.addEventListener("dblclick", onDouble);
    el.addEventListener("click", onClick, true);
    el.addEventListener("keydown", onKey);
    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("pointerdown", onDown);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      el.removeEventListener("dblclick", onDouble);
      el.removeEventListener("click", onClick, true);
      el.removeEventListener("keydown", onKey);
    };
  }, [apply, zoomAt, centre, fit]);

  return (
    <div className="topo">
      {error && <div className="banner warn">{error}</div>}
      <div className="zoom" role="group" aria-label={t("Zoom")}>
        <Button id={`${id}/zoom/in`} name={t("Zoom in")} look="quiet" effect="look" onPress={() => centre(STEP)}><Sign sign="+" name={t("Zoom in")} /></Button>
        <Button id={`${id}/zoom/out`} name={t("Zoom out")} look="quiet" effect="look" onPress={() => centre(1 / STEP)}><Sign sign="−" name={t("Zoom out")} /></Button>
        <Button id={`${id}/zoom/all`} name={t("Show all")} look="quiet" effect="look" onPress={fit} />
        <Button id={`${id}/zoom/actual`} name="100 %" look="quiet" effect="look" onPress={hundred} />
      </div>
      <div
        ref={canvas}
        className="canvas"
        style={{ aspectRatio: String(ratio), opacity: busy ? 0.5 : 1 }}
        aria-busy={busy}
        tabIndex={0}
        data-pannable
        role="group"
        aria-label={t("Map. Arrow keys move it, plus and minus zoom, 0 shows everything.")}
      >
        <div ref={host} className="zoomed" />
      </div>
      {/* each drawing enters its nodes anew: what they do belongs to what is drawn */}
      <MapNodes key={drawn.number} id={id} nodes={drawn.nodes} />
    </div>
  );
}
