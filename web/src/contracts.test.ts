/// <reference types="vite/client" />
import Ajv from "ajv/dist/2020";
import { describe, expect, it } from "vitest";

import schema from "../../contracts/errors/v2/schema.json";

const good = import.meta.glob<unknown>("../../contracts/errors/v2/good/*.json", { eager: true, import: "default" });
const bad = import.meta.glob<unknown>("../../contracts/errors/v2/bad/*.json", { eager: true, import: "default" });
const valid = new Ajv({ strict: true, allErrors: true }).compile(schema);

describe("the failure contract", () => {
  it("has examples of both kinds", () => {
    expect(Object.keys(good).length).toBeGreaterThan(0);
    expect(Object.keys(bad).length).toBeGreaterThan(0);
  });

  it.each(Object.entries(good))("accepts %s", (_, example) => {
    expect(valid(example)).toBe(true);
  });

  it.each(Object.entries(bad))("refuses %s", (_, example) => {
    expect(valid(example)).toBe(false);
  });
});
