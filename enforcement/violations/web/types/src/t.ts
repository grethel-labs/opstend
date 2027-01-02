//= W-1
import { Foo } from "./types"; //~ TS1484
import "./nothing.css"; //~ TS2882
export const a = (v: readonly string[]): string => v[0]; //~ TS2322
export interface O { x?: string }
export const o: O = { x: undefined }; //~ TS2375
export function r(k: Record<string, string>): string | undefined { return k.name; } //~ TS4111
export enum E { A } //~ TS1294
class P { go(): void { return; } }
export class Q extends P { go(): void { return; } } //~ TS4114
export function n(x: number): number | undefined { if (x > 1) { return 1; } } //~ TS7030
export function s(x: number): number { switch (x) { case 1: x++; case 2: return 2; default: return 3; } } //~ TS7029
export function u(): number { const q = 1; return 2; } //~ TS6133
export function up(z: number): number { return 2; } //~ TS6133
export function d(): number { return 1; return 2; } //~ TS7027
export const f: Foo = { y: 1 };
export const im = (x): number => 1; //~ TS7006 TS6133
