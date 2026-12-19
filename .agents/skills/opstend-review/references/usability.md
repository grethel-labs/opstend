# Can someone set up a service without knowing how it runs?

Run these tasks as a first-time operator who knows the desired outcome and has
ordinary account information. Use only what the app explains on the first attempt.
Do not coach with repository knowledge, deep links, a terminal or external docs.
If stuck, record the first obstacle before trying an assisted pass. Distinguish an
agent walkthrough from observed human use. Never infer user satisfaction from clicks.

Use a clean demo or authorized lab for changes. On a read-only target stop before
any change, including drafts, requests to a model or trials. Keep the remaining
steps untested. Record starting state, available hardware, permissions, language,
version and viewport. Repeat the main setup and recovery tasks on desktop and phone
from equivalent starting states. Discover the interface again each time.

## Tasks and acceptance criteria

Give only the goal to the tester. Use the other columns to assess what happened.
Include every applicable task. Reuse evidence from the portability and inference
checks. For each new service test its normal setup and one likely obstacle.

| Goal in the operator's words | What counts as success | What to challenge |
| --- | --- | --- |
| I want to try a catalog app privately. | I can tell what it does, accept suitable defaults, see who can reach it and use one feature. | Can I tell a temporary trial from a permanent installation and what happens to my data? |
| I have a project URL. Can I run it here? | I can supply the URL once and understand what Zorec proposes, the trial result and the reason for each approval. I can reach a working app without editing an adapter. | Try a bad input or failed trial in isolation. Can I correct just the problem, keep safe inputs and resume? |
| I want a system service such as a local assistant. | I choose the outcome. OpsTend recommends a suitable host and settings and explains the trade-offs. A dependent feature works. | Include a poor initial host with a suitable alternative and a fleet with no fit. Expect a clear next step in both cases. Avoid requiring engine, image or device expertise. |
| I left while setup was running. Can I continue? | I can find progress again, see whether to wait or act and reach the service from the result. A retry leaves one installation. | Check slow and interrupted work. Distinguish a finished job, a healthy service and the first useful operation. For a service without a UI use a consumer. |
| I want to change a setting and undo it. | I can return later, find the service settings, understand the effect, verify the change and reverse it. | Try built-in and provider-supplied settings. Check the same task with insufficient permissions. |
| Something went wrong. Can I recover safely? | I can explain the issue, see what is protected and take a safe next step without guessing. | Check a missing prerequisite, failed update or unavailable backup. Before removal, can I tell what will be lost and what can be restored? |

Apply the same questions about discovery, defaults, consequences, progress, first use
and recovery to host onboarding, network changes, backup and other core workflows.
Check whether familiar actions still mean the same thing across providers. Test
whether a second service can reuse an existing dependency without re-entering secrets.

Before each approval try to explain in plain language who gains access, what data
persists, any cost, resource or downtime impact and how to cancel. Flag surprises,
unexplained jargon, mixed languages, ambiguous units and technical choices with no
recommendation. Keep specialist controls discoverable. Verify that simplifying the
normal path preserves isolation, informed approval, accessibility and expert overrides.

## Record the effort and the outcome

Use one row per attempt. Record actual evidence, including the first hesitation or
wrong turn when observable. Never count an unavailable environment as a product failure.

| Task, target, width and start | Last verified outcome | Help and first obstacle | Actions (approvals included) | Required inputs / repeats | Active / waiting time | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| … | … | … | … | … | … | … |

- Count deliberate control activations and report approvals as a subset. Count edited
  fields separately from navigation. Note unnecessary decisions, backtracking and
  help used. Separate system waiting from active effort. Mark missing measurements
  unknown and exclude agent pauses from timing.
- Rate completion **independent** if the UI sufficed, **assisted** if outside help
  was necessary, or **stuck** if a product obstacle prevented completion. Mark
  unobserved outcomes **untested** with the reason. Flag unsafe behavior separately
  even if setup succeeded. Report a successful intermediate step as such.
- Compare like-for-like attempts with the previous review. Do not set a universal
  click budget. Prioritize unsafe outcomes, dead ends and avoidable decisions.
  For each major obstacle propose one change and a repeatable test of the same
  goal, including the safeguard that must still hold. Preserve what worked well.
