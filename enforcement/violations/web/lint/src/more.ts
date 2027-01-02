declare const q: any; //~ no-explicit-any
const len = (s: string): number => s.length;
export const a = (): number => len(q); //~ no-unsafe-argument
export function deep(x: number): number {
  if (x > 1) { if (x > 2) { if (x > 3) { if (x > 4) {
    if (x > 5) { return 1; } //~ max-depth
  } } } }
  return 0;
}
