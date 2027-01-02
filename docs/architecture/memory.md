# Memory

Part of applications ([apps.md](apps.md)) and of the agent ([agent.md](agent.md)): what an application is promised, what happens when memory runs short, and what becomes of a guard that is there already.

## 1. Promise

```
assignable = RAM − own use − reserve − GPU memory taken from RAM
free       = assignable − sum of claims
```

- Own use is system, agent and control plane, as measured. The reserve is 15 %, at least 512 MB, at most 8 GiB (unproven).
- **Every** start needs a claim, also trial, build, workshop and model. Move and update count both instances while both exist.
- A claim is the usual need from the package, after 14 days as measured; the limit is higher. A machine counts with its whole size, its guests count against the machine.
- Own graphics memory is a second budget per card.
- Trials and builds share a cap: the larger of 25 % and the smaller of 8 GB and 50 %.
- Too little: `unavailable/exhausted` with need, free, holders and remedies: other server, later, pause an application, or start anyway ([options.md](options.md) 5).
- What exists is adopted even if it promises too much; nothing is stopped.

## 2. Pressure

Before each start the agent recomputes the budget and sets `memory.low` to the promise and `memory.max` to the limit, with `oom.group`. The kernel holds both, also without agent.

Under pressure, what exceeds its promise ends by `rank`: trials, `first_to_go`, `throwaway`, `test`, `unknown`, `people`, `production`; never `required` or OpsTend. The early guard of the agent asks at 5 % free memory (at least 2 GiB, at most a tenth) and ends at 2 % (at least 1 GiB, at most a twentieth) when swap is nearly full.

## 3. A guard that exists already

Joining a server finds earlyoom, systemd-oomd and a timer of one's own that sets who ends first. The server's page shows it with its values. `Node.status` says who guards: `theirs` or `ours`.

| | `theirs` (default if one exists) | `ours` |
| --- | --- | --- |
| Early guard, order of ending | the one found; ours is off | the agent's, as in 2 |
| Promise and limit of each application | as in 2 | as in 2 |
| Files and settings found | untouched | kept unchanged, only the service is off |

- **Take over** is an order that a person approves, never a rule. The preview shows for each application and machine the value of today and the one afterwards.
- **Exactly one acts.** The two services exclude each other. If ours fails or does not come up after a restart, the service manager of the server switches the found one on again, without the agent, and a finding says so.
- **Switched on again by hand:** OpsTend respects it, writes nothing, goes back to `theirs` and says so on the page.
- **Give back** restores the service state from before the takeover. Leaving the fleet does the same.

## 4. Invariants

| No. | Invariant |
| --- | --- |
| MEM-1 | At most one guard ends programs on a server, and after a crash or restart exactly one |
| MEM-2 | No file of a guard that was found is changed or removed |
| MEM-3 | Taking over and giving back leaves files and service states as they were |
| MEM-4 | `required` and OpsTend are never ended to free memory for others |

Claims: APP-2 and KER-11 of [apps.md](apps.md) and [kernel.md](kernel.md).

## 5. Test cases

| Level | Cases |
| --- | --- |
| 2 | budget; two claims at once; who ends first, from random ranks and uses |
| 3 | takeover and return killed at every step: one guard acts |
| 7 | own timer, earlyoom and systemd-oomd: found, left alone, taken over, our guard killed, server restarted, found one switched on by hand, given back; files compared before and after |
| 11 | pressure on 1, 8 and 64 GB |
| 13 | built-in errors: both guards on, rank reversed |

## 6. Phase

N1: everything here except machines, which come with N3.
