import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { Seen } from "./Seen";

const root = document.getElementById("root");
if (root !== null) {
  createRoot(root).render(
    <StrictMode>
      <Seen observation={{ kind: "unknown", reason: "never_read" }} />
    </StrictMode>,
  );
}
