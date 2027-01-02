//= T-7
import { expect, it } from "vitest";
it.only("a", () => { expect(1).toBe(1); }); //~ no-focused-tests
it.skip("b", () => { expect(1).toBe(1); }); //~ no-disabled-tests
