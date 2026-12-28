// The speed tests block on a developer's machine, so a whole run there measures them after
// everything else, on a machine that is quiet again. Their budgets stay as they are.

/** The runs of Playwright for `npm run test:e2e` with these arguments. */
export function passes(args, env) {
  const chosen = env.CI || env.E2E_PROJECTS || env.E2E_BROWSER
    || args.some((a) => /^(--project|--ui$|--list$)/.test(a));
  if (chosen) return [{ args, env: {} }];
  // A file or title named on the command line may be in only one of the two.
  const both = [...args, "--pass-with-no-tests"];
  return [{ args: both, env: { E2E_WITHOUT: "large" } }, { args: [...both, "--project=large"], env: {} }];
}
