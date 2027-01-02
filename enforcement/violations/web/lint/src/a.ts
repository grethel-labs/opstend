import { b } from "./b"; //~ no-cycle
export const a = (): number => b();
