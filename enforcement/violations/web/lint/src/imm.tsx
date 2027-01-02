import { useState } from "react";
export function I1() { const [v] = useState<string[]>([]); v.push("x"); return <p>{v.length}</p>; }
export function I2({ p }: { p: { a: number } }) { p.a = 1; return <p>{p.a}</p>; } //~ immutability
export function I3({ list }: { readonly list: readonly string[] }) { return <p>{[...list].sort().join()}</p>; }
