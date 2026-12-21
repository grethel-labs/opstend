import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, onLive } from "../api";
import { Reloader } from "../reload";
import type { AppConfig } from "./types";

/** GET /api/workloads/{id}/config. `absent` only on 404 (a release without the endpoint): then the
 * tab is not offered. Any other failure keeps the tab and shows the error, so that a broken endpoint
 * never hides the page. Loaded again on job events through a Reloader: they come faster than answers
 * while jobs run, and starting over with each one would never show any. */
export type ConfigState = { status: "loading" | "absent" | "error" | "ok"; data: AppConfig | null; error: string | null; reload: () => void };

export function useConfig(workload: string): ConfigState {
  const [state, setState] = useState<Omit<ConfigState, "reload">>({ status: "loading", data: null, error: null });
  const reloader = useRef<Reloader | null>(null);
  useEffect(() => {
    let alive = true;
    setState({ status: "loading", data: null, error: null }); // never another application's values
    const loader = new Reloader((latest) => api.get<AppConfig>(`/api/workloads/${encodeURIComponent(workload)}/config`).then(
      (data) => { if (alive && latest()) setState({ status: "ok", data, error: null }); },
      (e: unknown) => {
        if (!alive || !latest()) return;
        if (e instanceof ApiError && e.status === 404) setState({ status: "absent", data: null, error: null });
        else setState((s) => ({ status: s.data ? "ok" : "error", data: s.data, error: String((e as Error).message ?? e) }));
      },
    ));
    reloader.current = loader;
    loader.now();
    const off = onLive((e) => { if (e.type === "job") loader.change(); });
    return () => { alive = false; off(); loader.stop(); };
  }, [workload]);
  const reload = useCallback(() => reloader.current?.now(), []);
  return { ...state, reload };
}
