import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { DemoPages } from "./demo/DemoPages";
import { Page } from "./elements";
import { ONLINE_DEMO } from "./mode";
import "./look/tokens.css";
import "./look/motion.css";
import "./styles.css";
// What belongs to one thing, after the frame so that it has the last word.
import "./components/console.css";
import "./components/zorec.css";
import "./components/appversions.css";
import "./pages/settings/settings.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Page>
      <DemoPages>
        <App />
      </DemoPages>
    </Page>
  </StrictMode>,
);

const secure = location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(location.hostname);
if ("serviceWorker" in navigator && secure && !ONLINE_DEMO) {
  navigator.serviceWorker?.register("/sw.js").catch(() => undefined);
}
