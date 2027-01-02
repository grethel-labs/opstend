//= W-1 W-2 W-3 W-4 W-5 W-6 W-7 W-9 W-10 W-11 W-12 X-1 G-4
import { useEffect, useMemo, useRef, useState } from "react"; //~ no-restricted-imports
import { useQuery } from "@tanstack/react-query"; //~ no-restricted-imports
export type Kind = "a" | "b" | "c";
declare const anything: any; //~ no-explicit-any
declare function later(): Promise<number>;
/** @deprecated use later */
declare function old(): void;
export function f1() { later(); } //~ no-floating-promises
export function f2(k: Kind): number { switch (k) { case "a": return 1; default: return 2; } } //~ switch-exhaustiveness-check
export function f3(x: string | null): number { return x!.length; } //~ no-non-null-assertion
export function f4(): string { return anything; } //~ no-unsafe-return
export function f5(): number { const s: string = anything; return s.length; } //~ no-unsafe-assignment
export function f6() { anything.go(); } //~ no-unsafe-call no-unsafe-member-access
export function f7(x: unknown): string { return x as string; } //~ no-unsafe-type-assertion
export function f8() { throw "x"; } //~ only-throw-error
export function f9() { old(); } //~ no-deprecated
// @ts-ignore //~ ban-ts-comment
export const g1 = 1;
export function g2() { console.log("x"); } //~ no-console
export function g3() { try { old(); } catch { } } //~ no-empty no-deprecated
export function g4() { return fetch("/x"); } //~ no-restricted-globals
export function g5() { return localStorage.length; } //~ no-restricted-globals
export function g6(a: number, b: number, c: number, d: number, e: number) { return a + b + c + d + e; } //~ max-params
export function H1({ value }: { value: string }) {
  const [draft, setDraft] = useState("");
  useEffect(() => { setDraft(value); }, [value]); //~ set-state-in-effect no-deriving-state-in-effects
  return <p>{draft}</p>;
}
export function H2({ on }: { on: boolean }) {
  if (on) { useState(0); } //~ rules-of-hooks
  return <p>hello</p>; //~ jsx-no-literals
}
export function H3({ id }: { id: string }) {
  useEffect(() => { document.title = id; }, []); //~ exhaustive-deps
  return <button onClick={() => later()}>{id}</button>; //~ forbid-elements no-misused-promises
}
export function H4() { return <p>{Date.now()}</p>; } //~ purity
export function H5({ list }: { list: string[] }) {
  list.push("x");
  return <ul>{list.map((x, i) => <li key={i}>{x}</li>)}</ul>; //~ no-array-index-key
}
export function H6() { const r = useRef(0); return <p>{r.current}</p>; } //~ refs
export function H7({ x }: { x: string }) { return <p dangerouslySetInnerHTML={{ __html: x }} />; } //~ no-danger
export function H8() { const Inner = () => <p />; return <Inner />; } //~ static-components
export function H9(p: { go: () => void }) { return <form onSubmit={async () => { await later(); p.go(); }} />; } //~ no-misused-promises
export default function D() { return useMemo(() => useQuery, []); } //~ no-default-export
/* eslint-disable */ //~ no-abusive-eslint-disable unused-disable
export const z = 1;
