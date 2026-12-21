// GET /api/secrets/applications (docs/design-app-config.md, "Interfaces").
import { useCallback, useEffect, useState } from "react";
import { api, ApiError, onLive } from "../api";

export type AppNeed = { name: string; kind: "missing" | "unbound" | "newer"; text: string };
export type AppSecrets = {
  id: string; name: string; settings: number; secrets: number; subscriptions: number;
  state: "complete" | "needs_you" | "waits"; path: string; needs: AppNeed[];
};
export type AppsSecrets = { applications: AppSecrets[] };

/** `absent` only on 404 (a release without the endpoint); another failure is shown, never hidden. */
export function useAppsSecrets() {
  const [state, setState] = useState<{ status: "loading" | "absent" | "error" | "ok"; data: AppsSecrets | null; error: string | null }>({ status: "loading", data: null, error: null });
  const load = useCallback(() => {
    api.get<AppsSecrets>("/api/secrets/applications").then(
      (data) => setState({ status: "ok", data, error: null }),
      (e: unknown) => setState((s) => e instanceof ApiError && e.status === 404
        ? { status: "absent", data: null, error: null }
        : { status: s.data ? "ok" : "error", data: s.data, error: String((e as Error).message ?? e) }),
    );
  }, []);
  useEffect(() => {
    load();
    return onLive((e) => { if (e.type === "job") load(); });
  }, [load]);
  return state;
}

/** Those that need a person first, then those that wait, then the rest; the server's order within. */
export function ordered(apps: AppSecrets[]): AppSecrets[] {
  const rank = { needs_you: 0, waits: 1, complete: 2 } as const;
  return apps.map((a, i) => ({ a, i })).sort((x, y) => rank[x.a.state] - rank[y.a.state] || x.i - y.i).map((x) => x.a);
}

/** Up to two letters for the tile of a name: the first letters of the first two words, else the first two letters. */
export function initials(name: string): string {
  const words = name.split(/[\s\-_.]+/).filter(Boolean);
  if (words.length === 0) return "?";
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
}
