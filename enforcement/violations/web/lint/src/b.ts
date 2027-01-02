import { a } from "./a"; //~ no-cycle
export const b = (): number => a();
