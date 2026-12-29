# Design: a memory guard on every host

This is a **design, approved by the owner on 2026-12-22; nothing is built yet.** The
decisions are in section 12. Status lives in the
[roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md). The code references
were read on `main` after pull request 543. It belongs to issue
[#568](https://github.com/grethel-labs/opstend/issues/568) and works together with part 0 of
the [workshop design](design-workshop.md).

The owner's decision, 2026-12-22: *the guard should become a native OpsTend system.*

## 1. Why

On 2026-12-22 a Proxmox host with 127 GB of memory ran out of it. One AI coding session on
the host had started 663 small test processes with no limit, together 66 GB. The kernel's
out-of-memory killer ends the process with the highest score, which is mostly its size. So it
ended **four VMs**, the largest single processes, among them the Directory's VM. The 663
processes that caused it went on. The Directory stayed off for hours, and OpsTend showed three
follow-up messages without naming the cause.

Three things went wrong, and each needs its own answer:

| What went wrong | Answer in this design |
| --- | --- |
| The kernel picked by size, not by importance | **an order** per host: which things are given up first and which last (section 4) |
| One group of processes could take the whole host | **ceilings** for groups: sandboxes, builds, the workshop, test VMs, named foreign work (section 5) |
| Nothing acted before the kernel did, and nobody was told | **a guard** that acts early while the host still answers, and a **message** with what was ended, why, and a way back (sections 6 and 8) |

One more fact makes all three harder. Graphics memory that an integrated GPU takes from system
memory (GTT on AMD) is **not** counted in any cgroup and not in the process's size. On that
host it was 34 GB in use and up to 62 GB possible. Ceilings and budgets that ignore it are
wrong (section 7).

### The stopgap on the first host

After the outage the same three parts were set up by hand on the first host:

1. **Order:** a timer sets `oom_score_adj` every minute from a small file. The Directory's VM
   gets −900, VMs people work on −300, every other VM +300, OpsTend, OpenBao and the model
   engine −800, AI coding sessions +200 and the work they start +700.
2. **Ceiling:** the slice of the AI coding sessions has `MemoryHigh` 40 GiB and `MemoryMax`
   48 GiB.
3. **Early action:** earlyoom asks the process with the highest score to end at 5 % available
   memory, and ends it at 2 %, without waiting for swap.

Section 10 says how OpsTend takes this over without a gap.

## 2. Goals and limits

Goals:

1. A new host is protected **without anyone configuring anything**: order, ceilings for
   OpsTend's own throwaway work, and the early guard are on by default.
2. The order comes from what OpsTend already knows, not from hand-kept lists of ids. A person
   can override it for one guest, application or service.
3. Under pressure the host gives up throwaway work first, then test machines, and required
   system services and OpsTend itself last.
4. Every intervention is a message: what was ended, by whom (the guard or the kernel), why,
   and a button to start it again (designed in #569 part 0; this design delivers the facts).
5. Settings are simple and the same on every host, changed through a job with a preview, and
   readable and operable by Zorec.

Limits:

- **Nothing that works today is switched off.** A host keeps everything it runs. Ceilings for
  foreign work are added only when a person names that work. Where safety and convenience
  conflict, it is a setting.
- OpsTend does not move or stop production applications to make room. That stays a job a
  person approves (or the existing policy allows).
- No new kernel or driver settings that need a reboot, unless a person chooses them
  (section 7.3).

## 3. What exists today

| Fact | Where |
| --- | --- |
| The root agent runs only allowed programs, in allowed forms. Host changes go through OpsTend's own validated root commands (`vpn-apply`, `proxmox-firewall`, `guest-vm`, `volume-room`, …). `qm`, `pct` and `pvesh` are refused; Proxmox is reached through its API | `agent.py:40` (`OPSTEND_COMMANDS`), `agent_rules.py:75` |
| A host reports its memory from `/proc/meminfo` (total, available) and its GPU memory (`mem_info_vram_*`, `mem_info_gtt_*` of each render node) | `adapters/linux.py:438,651,726`, `agent_rules.py:67` |
| Model sizing knows that GTT is outside every container limit, and when a GPU shares system memory | `model_sizing.py:8,38`, `model_service.py:469` |
| Placement keeps 15 % of a host's memory free and counts the reservations of other applications. It does not count GTT, and it does not count guests OpsTend did not make | `workloads/plan.py:316,342,458` |
| Every application container gets `--memory` from its adapter. Sandboxes and trials have fixed small limits | `workloads/plan.py:597`, `security/isolated.py:43`, `builder/image.py:349` |
| Applications are `production` or `sandbox` | `workloads/models.py:184` |
| VMs and containers OpsTend makes get their memory size from the request (`--memory`; LXC with `--swap 0`). VMs are tagged (`opstend-vm`) and their nodes labelled (`role=guest-vm`, `role=directory`) | `proxmox/guest_vm.py:193`, `proxmox/lxc_guest.py:1132`, `workloads/backends/vm.py:42`, `directory_vm.py:48` |
| System services are slots, filled built in, managed, external or not at all | `system_services.py:35` |
| The kernel log can be read (`journalctl -k --grep`) | `agent_rules.py:261` |
| Host settings exist, for example which storage and numbers OpsTend may use for containers; some of them are changed directly, not through a job | `api/containers_api.py:115` |
| Nothing sets `oom_score_adj`, a slice ceiling or an early guard. No message after an out-of-memory kill of the host | — |

## 4. The order

### 4.1 Classes, not numbers

Each process on a host belongs to one class. OpsTend derives the class from what it knows.
People see the class name, never the number.

| Class | Who, derived without hand work | `oom_score_adj` |
| --- | --- | --- |
| **OpsTend** | the controller, the root agent | −950 |
| **Required system services** | applications and guests that fill a system-service slot (Directory, secrets, identity, remote access, …), the Directory's VM (`role=directory`), OpsTend's own core guest | −900 |
| **Basic services of the host** *(change of 2026-12-28)* | services of the system a package brought, while they are small | −899 (only ever lowered) |
| **Production** | applications with `environment: production`, their VMs and containers; guests a person marked production | −600 |
| **People's machines** | workstation and TV VMs (tag `workstation`), guests a person marked so | −300 |
| **Unknown** | everything OpsTend did not make and nobody classified: VMs, services and processes of the host | 0 (the kernel's own choice) |
| **Test** | lab and test VMs a person marked test, applications in `sandbox` | +400 |
| **Throwaway** | sandbox trials, update reviews, builds, scans, the workshop | +800 |
| **First to go** | foreign work a person names (for example the slice of AI coding sessions) | +900 |

The numbers keep room between classes, so the kernel still prefers the larger process
**within** a class. Inside OpsTend's application VMs and containers, the same classes apply
to the processes there.

**Basic services of the host (change of 2026-12-28).** Measured on a real host: with only
the classes above, dozens of small services (Proxmox's daemons, cron, logind, dbus,
networking) have 666 points, more than a production VM. Ending them frees almost nothing
and leaves the host unusable. So:

- A service in `system.slice` whose unit comes from a package (`/usr/lib/systemd/system`,
  not replaced by a file in `/etc`) is basic. No list of names. Units somebody wrote,
  sessions and everything in `user.slice` stay unknown.
- A service holding more than 5 % of the memory **and** more than 512 MiB (`anon` + `shmem`
  of its cgroup, without the file cache) is left as it is, so a runaway service is still
  found. It is protected again when it shrinks. A service with an open graphics device
  is never basic: graphics memory is not counted there.
- Children inherit the value. That is why it is −899 and OpsTend's own −949: a process
  that carries one of these two outside what gets it has only inherited it, and gets the
  value from before (0 when nothing was noted), or the value of its own class. This is
  the only write to something unknown. So OpsTend's row above reads −949 in practice, and
  what its agent starts is not protected by it.

**Unknown stays neutral on purpose.** On a new host OpsTend cannot know whether a VM it did
not make is the owner's mail server or a test. Treating it as test (as the stopgap does)
would make a guess that can end production. The host page lists unknown guests with *"Mark
as production / people's machine / test"*; Zorec can do the same.

The AI engine (slot `ai-engine`) is a system service but not a required one. Its class is
production (decision 3 in section 12).

### 4.2 Overrides

A person can set the class of one guest, application or service. The override is stored with
that object, not with the host, so it follows a move. A person can also name foreign work by
systemd unit or slice (never by a process name pattern, which is too easy to match by
accident). That is how the AI sessions of the stopgap get the class *first to go*.

### 4.3 How the order is applied

| Kind | How OpsTend sets the class |
| --- | --- |
| Podman containers of applications | `--oom-score-adj` when the container is made (Podman's own option; the agent's rules for `podman run` get this option with a range check, and `--cgroup-parent` limited to OpsTend's slices) |
| systemd services (OpsTend's, and foreign units a person named) | a drop-in `OOMScoreAdjust=` (systemd's own setting) |
| Proxmox VMs (one `kvm` process each, in `qemu.slice/<id>.scope`) and LXC containers | Proxmox has no setting for it. A small ranker on the host writes `oom_score_adj` of the guest's processes at start and every 30 seconds (section 6.2) |

## 5. Ceilings for groups

A ceiling is a cgroup v2 limit on a group (`memory.high`: slowed down and reclaimed; and
`memory.max`: the kernel ends processes **inside the group only**). This is the answer to 663
small processes: they would have hit their own ceiling, and nothing outside it would have
been touched.

**What ends together is one container, never the shared slice.** `memory.oom.group` is set on
each throwaway container's own scope, so a container that runs over its limit is ended
whole, not half. It is **never** set on the shared throwaway slice. The slice has only
`MemoryHigh` and `MemoryMax`, and when the slice is full the kernel picks inside it, by score.
Otherwise one runaway sandbox would take every trial, review and build with it.

What OpsTend can really set, per kind:

| Kind | Ceiling | How |
| --- | --- | --- |
| Sandboxes, trials, update reviews | **group ceiling**, on by default | Podman with `--cgroup-parent=opstend-throwaway.slice`; the slice has `MemoryHigh` and `MemoryMax` |
| Builds and scans | the same slice | as above |
| The workshop as a container | the same slice | as above |
| The workshop as a VM, test VMs, OpsTend's guest VMs | **the VM's memory size** is the hard limit of the guest. A group ceiling for VMs is **admission**: a start that would put the class over its budget is refused or waits, with a sentence why | Proxmox API at start; no cgroup trick on running VMs, because a cgroup limit below a VM's size makes the kernel end the VM |
| LXC containers | their memory setting (Proxmox writes it to the cgroup); group ceiling as admission | Proxmox API |
| Foreign work a person names (a unit or slice) | `MemoryHigh` and `MemoryMax` on that unit or slice | drop-in, written by the root command |
| Unknown foreign processes | **none** | OpsTend does not limit what it did not make and nobody named. They get the order and the early guard |

Defaults: the throwaway slice gets 25 % of the host's budget (section 7) as `MemoryMax`,
20 % as `MemoryHigh`. The stopgap's values for the AI sessions (40 and 48 GiB)
become a named group on the first host (section 10).

**As built (shared ceiling).** `opstend-throwaway.slice` holds builds, scans and the trial
copies OpsTend makes (updates, restores, reviews); it is written by the job of the order, on
Podman hosts where systemd manages the groups. `MemoryMax` with `MemorySwapMax=0`; by
default `max(25 %, min(8 GB, 50 %))` of the host's memory, changed on the host's page. No
`MemoryHigh`: without swap it would only stall what is inside. What alone needs more than
half of the ceiling stays outside with its own limit, and nothing is refused. Sandboxes a
person installed stay outside: the group is for OpsTend's own throwaway work. VMs, LXC
containers, admission against a budget, the workshop and GTT are not part of it.

## 6. The guard before the kernel

### 6.1 Ways

**Way A (decided): standard parts, managed by OpsTend.**
- Order: the kernel's `oom_score_adj` (4.3).
- Ceilings: cgroup v2 through systemd slices and drop-ins (5).
- Early action: **earlyoom**, installed and configured by OpsTend as a managed package. It is
  packaged in Debian, Ubuntu, Fedora, openSUSE and Alpine. It is small, locks itself in
  memory, runs as its own service, and keeps working when OpsTend's controller is slow or
  gone, which is exactly the moment it is needed. It picks by `oom_score`, which already
  holds the order of section 4. It can call a program after each action (`-N`), which OpsTend
  uses to record the event.
- OpsTend's part: compute classes, write the configuration through a new root command,
  run the ranker, read the events, show and explain everything.

**Way B: a guard of OpsTend's own in the agent.** OpsTend knows the most, including GTT, and
could end things gently (stop a sandbox through its job, shut a test VM down through the
Proxmox API). Against: it is a Python service that would have to act exactly when memory is
short; it reinvents a tool that exists and is proven; and a bug in it ends the wrong things.
**Taken from it:** a gentle first step at a *warning* level (6.3), done by OpsTend's normal
jobs, before earlyoom's hard levels.

**Way C: systemd-oomd.** It acts on pressure (PSI) per cgroup and ends whole groups, which
suits slices. It is on by default on Fedora and Ubuntu desktops. Against: it is not on Proxmox
or Debian by default, it does not exist with OpenRC (Alpine), and it ends whole cgroups, so a
VM is either kept or ended, with no order between VMs in one slice. **Selectable:** on a host
where systemd-oomd already runs, OpsTend keeps it (nothing is switched off), uses it as the
actor, sets `ManagedOOMPreference` from the classes, and does not install earlyoom. Two
guards on one host would fight.

### 6.2 What runs on the host (way A)

| Part | What it is |
| --- | --- |
| `opstend memory-guard-apply` | a new root command (next to `vpn-apply` and `proxmox-firewall`). Input: the host's classes, ceilings and levels as JSON. It writes `/etc/opstend/memory-guard.json`, the throwaway slice, drop-ins for named units, earlyoom's configuration, and reports what it found and changed. `--inspect` only reads, including a hand-made setup (section 10) |
| `opstend memory-guard rank` | the ranker, a systemd timer every 30 seconds: reads the file, sets `oom_score_adj` of guests and listed processes, writes nothing else |
| `opstend memory-guard event` | called by earlyoom after an action. It writes one line to a root-owned event file (what, class, memory, levels), which the controller reads as a host fact |
| earlyoom | the package, with OpsTend's configuration: levels from the settings, `-N` to the event command, and no `--prefer` patterns (the order comes from the scores) |

The ranker is a timer and not part of the agent, so it works when the controller is far
away or busy. Between a guest's start and the next run there are at most 30 seconds with
the kernel's own score. That is acceptable, because the early guard and the ceilings work at
once.

### 6.3 Levels

| Level | Default | Who acts | What happens |
| --- | --- | --- | --- |
| Warning | available below 10 % (at least 4 GiB) for 2 minutes | OpsTend | a notice naming the largest users, the GTT in use, and the classes (#568 point 5). OpsTend's own work that makes itself again is stopped through its normal jobs, with the reason (rule below). A setting can turn that off |
| Early action | available below 5 % (at least 2 GiB) | earlyoom, `SIGTERM` | the process with the highest score is asked to end |
| Last step | available below 2 % (at least 1 GiB) | earlyoom, `SIGKILL` | it is ended |
| Kernel | nothing left | the kernel | as today, but with the order of section 4 |

**Rule for the warning level: OpsTend stops without asking only what makes itself again.**
Trials, update reviews, builds and scans are started again by OpsTend on the next attempt, and
nobody loses work, so they are stopped. Everything else in the throwaway class, the workshop
above all, is **not** stopped at the warning while a person is in it or a task runs: the
person or the task gets a notice instead (in the chat and on the task card), with the memory
numbers and a button to stop or shrink it. An idle workshop with no person and no task is
stopped like the rest. The early action and the last step (earlyoom) and the kernel still
follow the order, so the host stays protected if nobody reacts.

**How the levels reach earlyoom (built, stage 2).** earlyoom takes percentages only, at most
10 % and 5 % here: the targets above, in GiB, are divided by what earlyoom compares against and
computed once per host, when it is switched on. From 1.8 that is available memory plus
anonymous pages (measured then), before 1.8 the total memory; the version is read from the
program. So GTT or anything else that changes what is in use afterwards moves the real level,
downwards when GTT grows: a limit, not corrected silently. A new job computes anew. Page and
job name the level as "about". Swap: `-s 90,80`, so that swap with room is used first and
untouched swap does not let the guard end what could still be moved.

**The warning as built.** It needs no guard switched on and nothing new on the host: it
is read from the memory each machine reports anyway. A host is short below a tenth of its
memory available, at most 8 GB, at least 4 GB but no more than a fifth of a small host. It
is said after five minutes, or at once below 2 % or 1 GB, once per shortage, which ends a
quarter above the level. Only then is the host asked who holds the memory; what ZFS keeps
as a cache and gives back counts as available. Stopping OpsTend's own throwaway work at
this level is not built.

**Given more than there is.** The host page shows what its VMs may take at most and are
held at least (the ballooning minimum, else all of it). A notice stands only when the
least, of the VMs that run or start with the host, is more than the host has. A container's
memory is a limit and does not count.

The percentages with a floor in GiB make small and large hosts both sensible: 5 % of a 4 GiB
host is too little to act on, 5 % of 128 GiB is plenty.

## 7. Graphics memory (GTT)

### 7.1 Counting it

A GPU that shares system memory takes its buffers from RAM, outside every cgroup. OpsTend
already reads `mem_info_gtt_used` and `mem_info_gtt_total`. From that:

- **Budget of a host** = memory − reserve for the host itself − GTT in use **or** GTT planned
  by the model engine's sizing, whichever is larger. Placement, admission of VMs (section 5)
  and the class budgets use this number, not the raw memory.
- The warning (6.3) names the GTT in use, so "available is low" is not blamed on processes
  that are innocent.
- Earlyoom acts on available memory, and GTT pages do lower it. What earlyoom cannot see is
  **who** holds them: the model engine looks small by its own size. That is why its class is
  set explicitly and not by size (section 4.1, decision 3).

### 7.2 Showing it

The host page shows memory as one bar: required services, production, people's machines,
unknown, test, throwaway, GTT, free, reserve. The same numbers are a Zorec tool.

### 7.3 Capping it (optional)

The amdgpu driver can cap GTT with a kernel option (`amdgpu.gttsize`, or `ttm.pages_limit`).
That needs a reboot and can make a model no longer fit. It is **off by default** and offered
as a choice on the host page with the effect on the model table shown first. It is not part of
the first stages.

## 8. After an intervention

The **message** (one cause, the follow-up messages folded under it, *Start it again* with a
preview and a memory check) is designed once, in part 0 of the
[workshop design](design-workshop.md). This design delivers what that message needs
and does not design it a second time:

- an **event record** per intervention: time, host, actor (`warning` / `earlyoom` /
  `kernel`), what was ended (guest, application, unit or process, with its class), its memory
  and the GTT then, the largest users at that moment, and whether it is a thing OpsTend can
  start again. Sources: the event file of 6.2 and the kernel log (`journalctl -k --grep "Out of
  memory"`), which OpsTend can already read;
  Built without `-N`: Debian's earlyoom runs as a dynamic user and could not write such a
  file. `memory-facts` reads the kernel's lines from the kernel journal and earlyoom's from its
  unit; the ranker keeps a small list of what could be ended next, so an event can say what it
  belonged to. earlyoom's line also carries the command line, unchanged (a line break in it
  starts another entry of the unit), so a name is taken only where that list has the process
  under the same number and name. The ranker also notes the largest groups with their own
  memory (no page cache) and graphics memory taken from the system, so the message and the page
  name who held the most just before an event, and how that grew in the hour before. The controller asks only for events since it last heard
  (`memory-facts --events`, no process is read), and tells about one application at most once in
  six hours;
- **As built (message and start again).** Each guest or application that still stands is one
  entry with its cause and a job only a person starts; the job measures free memory first and
  refuses where it is too little, with a job of its own to start it all the same;
- the **link** from a stopped guest or application to that event, so that "the Directory does
  not answer" can name it as the cause;
- **start again by itself** as a setting per class (#568 point 3): off by default, on by
  default only for required system services; never while available memory is still below the
  warning level, and at most once per hour per object, so a storm does not loop.

## 9. Settings

One section *Memory* on each host's page, and fleet-wide defaults under the system settings.
It is built from the element system (#566), so Zorec can read and operate it like any page.
Every change is a **job with a preview** that shows the resulting order table ("ended first:
…; ended last: …"), the ceilings, and what changes on the host.

| Setting | Default |
| --- | --- |
| Guard on | yes |
| Actor | earlyoom; systemd-oomd where it already runs |
| Reserve for the host | 8 GiB or 10 %, whichever is larger |
| Warning, early action, last step | 10 % / 5 % / 2 %, floors 4 / 2 / 1 GiB |
| Stop own throwaway work at the warning | yes, only work that makes itself again (6.3) |
| Throwaway ceiling | `MemoryHigh` 20 %, `MemoryMax` 25 % of the budget |
| Budget for test VMs (admission) | none (no limit, as today) |
| Named groups | none |
| Start again by itself | required system services only |
| Class of a guest, application, unit | derived; override per object |
| GTT cap | off |

Zorec gets `memory_guard_status(host)` (order, ceilings, levels, the bar of 7.2, the last
events) and `prepare_memory_guard_change(host, …)`, from the same tool registry as everything
else. Marking an unknown guest is the same job.

## 10. Taking over the stopgap without a gap

The first host already runs the hand-made order, ceiling and earlyoom. The first apply job on
any host does this:

1. **Inspect** (`memory-guard-apply --inspect`): find earlyoom and its configuration, timers
   or scripts that write `oom_score_adj`, and limits on slices. The preview lists them as
   *found*, with *"OpsTend will take this over"*.
2. **Import as settings:** the hand-made values become the host's settings, so nothing gets
   weaker. The protected VM becomes class *required system services* (it already is by
   derivation); the VMs people work on become *people's machines*; the AI session slice
   becomes a named group with its two limits and the class *first to go*. The hand rule
   "every other VM is a test" is not lost: **each guest it covers at the moment of the
   takeover is proposed in the preview, one by one, as class *test***. Each proposal is an
   override on that guest and can be deselected before approving. Only guests that appear
   **later** and that nobody classified are neutral (decision 2).
3. **Apply** OpsTend's configuration, run the ranker once, **read back** the score of every
   listed process and the limits of every slice.
4. Only when the read-back matches: **stop the hand timer** and keep a copy of the hand files
   under `/etc/opstend/memory-guard/replaced/`. Earlyoom keeps running throughout; only its
   configuration file is replaced, followed by a restart that takes under a second.
5. **Way back:** the job's undo puts the copied files back and starts the hand timer again.

The hand timer and OpsTend never fight over a value for more than one step, because step 4
follows the read-back in the same job.

**As built (stage 2).** The takeover switches the hand timer off and leaves every file of it
where it is; a copy goes to `/etc/opstend/memory-guard/replaced/`. earlyoom is not touched.
A state file says which of the two writes (`preparing`, `ours`, `restoring`), and
OpsTend's ranker sees to it after a crash or a restart. Only the form "timer that runs a
script once" is taken. Imported are the values that hold at that moment, not the script's
rules: a guest that appears later is classified by OpsTend. A value kept for a group is kept
for its whole path on the host, never inside a guest or container. Where theirs does not start
on the way back, OpsTend's order goes on.

## 11. Stages and live tests

| Stage | Content |
| --- | --- |
| 1. Show | classes derived and shown, the memory bar with GTT, unknown guests listed, events read from the kernel log. Nothing on the host changes |
| 2. Order and guard | `memory-guard-apply`, the ranker, earlyoom managed, the event command, the takeover of section 10, the event records for #569 part 0 |
| 3. Ceilings | the throwaway slice for sandboxes, trials, reviews, builds and the workshop; GTT in placement and admission |
| 4. Named groups and warning | ceilings for named foreign units and slices, the warning level with its notice and the stop of own throwaway work, a warning when guests' configured memory exceeds the host |
| 5. Choices | systemd-oomd as actor, start again by itself, the GTT cap, Alpine with OpenRC (cgroups through OpenRC's `rc_cgroup_*`) |

Each stage has a live test on lab machines. Memory pressure is created **only inside a lab
VM**, never on a host that carries production:

1. A lab VM as a host with Proxmox nested or plain Debian, a few guests of each class, and
   **two** throwaway containers, one of which eats memory: the slice ceiling ends **only that
   container**, whole; the other throwaway container and everything outside the slice keep
   running.
2. The same with 600 small processes in a named group (the case of 2026-12-22): the group's
   ceiling holds, the guests keep running.
3. A memory eater among *unknown* processes: earlyoom ends the eater at the early level; the
   required-service guest and the production guest keep running; an event record names it.
4. The kernel itself (earlyoom stopped for the test): the order holds; the test guest goes
   first.
5. The takeover of section 10 on a lab VM with a copy of the hand-made setup: no minute
   without an order (scores checked every 10 seconds during the job); undo restores it.
6. A host where systemd-oomd runs: OpsTend keeps it and installs no earlyoom.
7. A GPU lab host with a model loaded (or a GTT allocation test): the budget drops by the GTT,
   and a VM start that would not fit is refused with the numbers.

## 12. Decided (2026-12-22)

The owner approved the design with these eight decisions.

| # | Topic | Decision |
| --- | --- | --- |
| 1 | The way | **A** (kernel order, systemd slices, earlyoom, managed by OpsTend), with C used where it already runs, and the gentle warning step of B |
| 2 | Guests OpsTend did not make and nobody classified | **Neutral**, listed on the host page to be marked. Guessing "test" can end production on a new host. At the takeover of the stopgap, the guests its rule covers then are proposed one by one as *test* (section 10), so nothing gets weaker there |
| 3 | Class of the AI engine (model service) | **Production**. Zorec works without a model; the Directory and secrets do not work without their VMs |
| 4 | Own throwaway work at the warning level | **Stopped without asking, but only what makes itself again** (trials, reviews, builds, scans), with a notice. The workshop with a person in it or a task running is never stopped without asking (rule in 6.3) |
| 5 | Starting again by itself after an intervention | **Only required system services**, by default; others offered as a button |
| 6 | Guard on by default | **On every host**, including hosts that already run without problems: it only adds order and early action; it limits nothing foreign that nobody named |
| 7 | GTT cap through a kernel option | **Not now**; offered later as a choice with the effect on models shown |
| 8 | Default ceiling for throwaway work | 25 % of the host's budget, 20 % before it is slowed down |
