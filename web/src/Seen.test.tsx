import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { Seen } from "./Seen";

describe("Seen", () => {
  it("shows the value with its source", () => {
    const html = renderToStaticMarkup(<Seen observation={{ kind: "known", value: "on", source: "agent" }} />);
    expect(html).toBe('<span data-state="known">on (agent)</span>');
  });

  it("says that a value is unknown instead of showing an empty one", () => {
    const html = renderToStaticMarkup(<Seen observation={{ kind: "unknown", reason: "unreachable" }} />);
    expect(html).toBe('<span data-state="unknown">Unknown: the source did not answer.</span>');
  });
});
