// The ground behind Zorec says the mood of the systems: a colour (zorec.css), and a filling or
// an edge that says it without the colour. Which mood holds is decided in one place,
// components/mascot/status.ts.
import type { MoodName } from "../../components/mascot/art";
import type { Pen } from "../pen";
import type { PoseName } from "./poses";

/** Marks a text for the translation catalogs; it is translated where it is shown. */
const t = (text: string) => text;

interface Mood {
  pose: PoseName;
  /** Part of the name of the figure: "Ask Zorec · waits for you". */
  name: string;
  ground: Pick<Pen, "fill" | "gap" | "angle">;
  edge?: "thin" | "dashed" | "double";
}

export const MOODS: Record<MoodName, Mood> = {
  quiet: { pose: "calm", name: t("calm"), ground: {} },
  sleepy: { pose: "dozes", name: t("dozing"), ground: { fill: "dots", gap: 9 }, edge: "thin" },
  approval: { pose: "waits", name: t("waits for you"), ground: { fill: "waves", gap: 9 } },
  working: { pose: "works", name: t("working"), ground: { fill: "hachure", gap: 6, angle: 90 } },
  maintenance: { pose: "maintenance", name: t("maintenance"), ground: { fill: "cross-hatch", gap: 8 } },
  warning: { pose: "problem", name: t("flagged"), ground: { fill: "hachure", gap: 9 } },
  critical: { pose: "problem", name: t("several problems"), ground: { fill: "hachure", gap: 4 }, edge: "double" },
  offline: { pose: "offline", name: t("no connection"), ground: {}, edge: "dashed" },
  recovered: { pose: "done", name: t("healthy again"), ground: { fill: "dashed", gap: 7 } },
  embarrassed: { pose: "own-mistake", name: t("own mistake"), ground: { fill: "dots", gap: 5 } },
};
