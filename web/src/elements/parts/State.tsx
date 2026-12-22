// The state of something in one word: written by hand, with a sign, so the colour only repeats it.
import type { ReactNode } from "react";
import "./state.css";

export type Tone = "ok" | "warn" | "bad" | "info" | "plain";

/** What is a sign already ("✓") gets no second one. */
const isSign = (children: ReactNode) => typeof children === "string" && children.length === 1;

export const State = ({ tone, children }: { tone: Tone; children: ReactNode }) => <span className={`pill ${tone}${isSign(children) ? " signed" : ""}`}>{children}</span>;
