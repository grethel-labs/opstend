import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, onLive } from "../api";
import type { AppConfig } from "./types";

/** GET /api/workloads/{id}/config. `absent` only on 404 (a release without the endpoint): then the
 * tab is not offered. Any other failure keeps the tab and shows the error, so that a broken endpoint
 * never hides the page. Loaded again on job events. */
export type ConfigState = { status: "loading" | "absent" | "error" | "ok"; data: AppConfig | null; error: string | null; reload: () => void };

export function useConfig(workload: string): ConfigState {
  const [state, setState] = useState<Omit<ConfigState, "reload">>({ status: "loading", data: null, error: null });
  const turn = useRef(0);
  const load = useCallback(() => {
    const mine = ++turn.current;
    api.get<AppConfig>(`/api/workloads/${encodeURIComponent(workload)}/config`).then(
      (data) => mine === turn.current && setState({ status: "ok", data, error: null }),
      (e: unknown) => {
        if (mine !== turn.current) return;
        if (e instanceof ApiError && e.status === 404) setState({ status: "absent", data: null, error: null });
        else setState((s) => ({ status: s.data ? "ok" : "error", data: s.data, error: String((e as Error).message ?? e) }));
      },
    );
  }, [workload]);
  useEffect(() => {
    load();
    return onLive((e) => { if (e.type === "job") load(); });
  }, [load]);
  return { ...state, reload: load };
}
