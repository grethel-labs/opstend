// A test page of the demo at #/demo/elements: every shape, every mark and every movement of
// the ground (elements/, look/) side by side, before any real page uses them. It is not in
// the navigation and only for whoever works on the web app, so its texts are not translated.
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { Inside, useElement, usePage, type AnySpec, type ListSpec, type MarkKind, type Shape } from "../elements";
import { expose } from "../elements/Page";
import { enter, leave, type Entering } from "../look/motion";
import { Sketch } from "../look/Sketch";
import { draw, type Fill } from "../look/pen";
import type { ShapeName } from "../look/shapes";
import "./elements-demo.css";

declare global {
  interface Window {
    elementsDemo?: { renders: number; mount: (count: number, how: How) => number; pen: typeof draw };
  }
}

/** What stands in "Many": plain nodes, elements, or boxes with and without their outline by hand. */
type How = "bare" | "elements" | "boxes" | "drawn";

const KINDS: MarkKind[] = ["important", "edited", "missing", "problem", "new", "done"];
const FORMS: Shape[] = ["box", "pill", "circle", "row"];
const MOVES: Entering[] = ["page", "tab", "sheet", "window", "band", "note", "toast", "pose", "ground"];
const nothing = async () => ({ ok: true }) as const;
let renders = 0;

function Part({ spec, shape = "box", fill, bare = false, children }: { spec: AnySpec; shape?: Shape; fill?: Fill; bare?: boolean; children?: ReactNode }) {
  renders++;
  const props = useElement(spec, { shape });
  return <div {...props} className={`ed-part ed-${shape}`}>{!bare && <Sketch shape={shape} fill={fill} />}<Inside of={spec.id}>{children}</Inside></div>;
}

/** Comes in and goes out on demand: `page.invoke("moves/sheet", "come")`. */
function Move({ what }: { what: Entering }) {
  const box = useRef<HTMLDivElement>(null);
  const [here, setHere] = useState(true);
  const come = async () => { setHere(true); requestAnimationFrame(() => box.current && enter(box.current, what)); return { ok: true } as const; };
  const go = async () => { if (box.current) await leave(box.current); setHere(false); return { ok: true } as const; };
  return (
    <Part spec={{ id: `moves/${what}`, kind: "button", name: what, actions: [{ name: "come", effect: "look", run: come }, { name: "go", effect: "look", run: go }] }}>
      {here && <div ref={box} data-move={what}>{what}</div>}
    </Part>
  );
}

// A small fact, a name and a value, once plain and once as an element.
function Bare({ i }: { i: number }) {
  return <span className="ed-dot"><b>Fact</b> {i}</span>;
}
function Dot({ i }: { i: number }) {
  renders++;
  return <span {...useElement({ id: `many/${i}`, kind: "fact", name: "Fact", value: String(i) })} className="ed-dot"><b>Fact</b> {i}</span>;
}

export function ElementsDemo() {
  const page = usePage();
  const [many, setMany] = useState<{ count: number; how: How } | null>(null);
  const [label, setLabel] = useState("Its words");
  useLayoutEffect(() => {
    window.elementsDemo = {
      get renders() { return renders; },
      mount: (count, how) => {
        flushSync(() => setMany(null));
        const start = performance.now();
        flushSync(() => setMany({ count, how }));
        return performance.now() - start;
      },
      pen: draw,
    };
    const hide = expose(page);
    return () => { hide(); delete window.elementsDemo; };
  }, [page]);
  const rows = useMemo<ListSpec["rows"]>(() => ({ count: 800, at: (i) => ({ id: `guests/${100 + i}`, kind: "row", name: `Guest ${100 + i}` }) }), []);
  const dots = useMemo(() => many && Array.from({ length: many.count }, (_, i) =>
    many.how === "bare" ? <Bare key={i} i={i} />
    : many.how === "elements" ? <Dot key={i} i={i} />
    : <span key={i} className="ed-box" style={{ width: 60 + (i % 50) }}>{many.how === "drawn" && <Sketch shape="box" seed={(i % 12) + 1} />}</span>), [many]);
  return (
    <main id="main" className="ed">
      <h1>Elements and look: the ground</h1>
      <Part spec={{ id: "shapes", kind: "section", name: "Shapes" }} bare>
        {FORMS.map((shape) => <Part key={shape} spec={{ id: `shapes/${shape}`, kind: "text", name: shape }} shape={shape}>{shape}</Part>)}
        <Part spec={{ id: "shapes/chosen", kind: "text", name: "Chosen" }} shape="pill" fill="zigzag">chosen</Part>
        <Part spec={{ id: "shapes/filled", kind: "text", name: "Filled" }} fill="solid">filled</Part>
        <Part spec={{ id: "shapes/look", kind: "text", name: "Look here" }} fill="hachure">look here</Part>
        {(["underline", "right", "down", "bubble", "top", "side"] satisfies ShapeName[]).map((s) => <div key={s} className="ed-part ed-box">{s}<Sketch shape={s} /></div>)}
      </Part>
      <Part spec={{ id: "marks", kind: "section", name: "Marks" }} bare>
        {KINDS.flatMap((kind) => FORMS.map((shape) =>
          <Part key={kind + shape} spec={{ id: `marks/${kind}/${shape}`, kind: "text", name: `${kind} ${shape}` }} shape={shape}>{kind}</Part>))}
      </Part>
      <Part spec={{ id: "actions", kind: "section", name: "Actions" }} bare>
        <Part spec={{ id: "actions/words", kind: "field", name: "Words", value: label, actions: [{ name: "set", effect: "draft", run: async (input) => { setLabel(String(input)); return { ok: true }; } }] }}>{null}</Part>
        <p {...useElement({ id: "actions/plain", kind: "text", name: "Plain words", value: label })}>{label}</p>
        <Part spec={{ id: "actions/restart", kind: "button", name: "Restart", actions: [{ name: "press", effect: "change", run: async () => ({ ok: true, job: "job-1" }) }, { name: "at-once", effect: "change", run: nothing }] }}>restart</Part>
        <Part spec={{ id: "actions/approve", kind: "button", name: "Approve", actions: [{ name: "press", effect: "change", by: "person", call: "POST /api/jobs/{}/approve", run: nothing }] }}>approve</Part>
        <Part spec={{ id: "actions/off", kind: "button", name: "Off", disabled: "The machine is switched off.", actions: [{ name: "press", effect: "look", run: nothing }] }}>off</Part>
        <Part spec={{ id: "actions/token", kind: "secret", name: "Token", value: "never-in-the-index", actions: [] }}>token</Part>
      </Part>
      <Part spec={{ id: "guests", kind: "list", name: "Guests", rows } as ListSpec} bare>
        <table><tbody>{[100, 101, 102].map((n) => <Guest key={n} id={`guests/${n}`} name={`Guest ${n}`} />)}</tbody></table>
      </Part>
      <Part spec={{ id: "moves", kind: "section", name: "Movement" }} bare>{MOVES.map((what) => <Move key={what} what={what} />)}</Part>
      <div className="ed-edge"><Part spec={{ id: "edge", kind: "text", name: "At the edge" }}>at the edge</Part></div>
      <Part spec={{ id: "many", kind: "section", name: "Many" }} bare>{dots}</Part>
    </main>
  );
}

function Guest({ id, name }: { id: string; name: string }) {
  return <tr {...useElement({ id, kind: "row", name })}><td>{name}</td><td>running</td><td>host-b</td></tr>;
}
