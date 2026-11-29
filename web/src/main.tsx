import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ONLINE_DEMO } from "./mode";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

const secure = location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(location.hostname);
if ("serviceWorker" in navigator && secure && !ONLINE_DEMO) {
  navigator.serviceWorker?.register("/sw.js").catch(() => undefined);
}
