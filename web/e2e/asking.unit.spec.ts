// The asking calls (group `ask` of changing-calls.json): a person sends them with one press,
// Zorec only after a person said yes. So every page that sends one has to declare it on the
// control (`call`), or Zorec's press would send it unasked.
import { readFileSync } from "node:fs";
import { relative } from "node:path";
import { expect, test } from "@playwright/test";
import { ASKING } from "../src/elements/asking";
import { changingCalls, sources, SRC } from "./changing-calls";

const ask: string[] = JSON.parse(readFileSync(new URL("./changing-calls.json", import.meta.url), "utf8")).groups.ask;
// Zorec's own window: what it sends is not offered to Zorec as an action.
const OWN = ["POST /api/zorec", "POST /api/zorec/console"];
// The page sends it by itself and when a draft changes; no control stands for it.
const WITHOUT_CONTROL: Record<string, string> = { "components/WhoKeepsAccess.tsx": "POST /api/proxmox/firewall/{}/check" };

test("the list in elements/asking.ts and the group ask say the same", () => {
  expect(Object.keys(ASKING).sort()).toEqual(ask.filter((call) => !OWN.includes(call)).sort());
});

test("every file that sends an asking call declares it on a control", () => {
  const missing: string[] = [];
  for (const file of sources()) {
    const name = relative(SRC, file);
    const text = readFileSync(file, "utf8");
    for (const sent of changingCalls([file])) {
      const call = Object.keys(ASKING).find((known) => sent.startsWith(known) && sent.length === known.length);
      if (call && WITHOUT_CONTROL[name] !== call && !text.includes(`"${call}"`)) missing.push(`${name}: ${call}`);
    }
  }
  expect(missing, "give the control call=\"…\" (and asks=\"…\")").toEqual([]);
});
