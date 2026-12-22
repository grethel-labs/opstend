// Whether the speed budgets of the design block, or only a collapse does.
//
// The runners of GitHub are shared and differ from run to run: the same code took twice as
// long in one run as in the next, and a pull request that changed nothing about speed fell
// out of the merge queue. So the budgets block where a red test can be looked at in peace: on
// a developer's machine and in the nightly run on main (or one started by hand). For pull
// requests, the merge queue and releases a time blocks at COARSE times its budget; what comes
// out the same on every machine (renders, one time against another in the same run) always blocks.

/** How far over its budget a time may be where the budgets themselves do not block. */
export const COARSE = 3;

export function strict(env: Record<string, string | undefined>): boolean {
  if (!env.GITHUB_ACTIONS) return true;
  return env.GITHUB_EVENT_NAME === "schedule" || env.GITHUB_EVENT_NAME === "workflow_dispatch";
}

/** What a budget is multiplied by in this run. */
export const room = (env: Record<string, string | undefined>) => (strict(env) ? 1 : COARSE);
