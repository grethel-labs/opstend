# Recovery after a total loss

How a fleet comes back from the sheet and one place with a copy, without OpsTend, registries or a sign-in service.
Package, code and points: [backup.md](backup.md). Bytes and order of checks: [formats.md](formats.md) 8. New history: [ledger.md](ledger.md) 3.
Invariants BAK-6, BAK-8, BAK-10 and BAK-13 of [backup.md](backup.md) 5 belong to it.

## 1. Two ways in

| Way | |
| --- | --- |
| `opstend local rebuild` in the terminal | always |
| "Restore my OpsTend" on the first page of a fresh installation, before any account exists | the same steps with the same program; the person chooses the place and sees the progress. The code is typed in the terminal, or into this page after a warning. No other page ever takes it |

The first page is protected by the setup code ([ledger.md](ledger.md) 5).

## 2. Steps

1. Read the sheet, find packages at every place it names, say if a newer number exists but cannot be read.
2. Check the package in the order of [formats.md](formats.md) 8.
3. Preview: what comes back, from when, what is lost, what does not fit, how long it takes by the measured durations.
4. Collect ledger ends of every server that still answers; write the entry `key` with a new history, signed by the code.
5. Control plane, then secrets store with the snapshot and key that belong together, then time, names, people.
6. Applications by rank. Each is usable as soon as its own check passes.
7. A list of what is missing, which stays on the start page for two weeks, with everything withdrawn since the package was written.

**Points without a record.** The repositories are read before the preview. A point that is newer than the package or unknown to it is taken over if its key is in the ledger or opens with the code, and its mark names source, time and release. It stands in the preview as "found, newer than the saved state", preselected after an outage, never after a break-in. What cannot be assigned is listed and never thinned out. Points of Proxmox Backup Server follow the same rule once that driver exists ([backup.md](backup.md) 3.1).

**Notices in the browser** are signed with a key that lies in the secrets store and returns with it. After step 5 each person gets a test notice. A device that cannot be reached stands on the person's page and in the list of step 7 with the button "Subscribe again".

Each step is `read_first` and can be started again after an interruption. The turning point is the entry `key`.

## 3. After an outage, after a break-in

| | After outage | After break-in |
| --- | --- | --- |
| State | newest verified | data up to a chosen moment |
| Trust | taken from the ledger | every entry that gives trust is shown line by line; only chosen ones remain |
| Servers | rejoin with their node key | those with a full console or unclear state are set up anew |
| Secrets | stay | everything the control plane could read is replaced |
| Surviving servers | run on, adopt the new history, keep every `close` they know | the same; old links are refused |

## 4. Other hardware

First each application gets a verdict: `fits`, `fits with a change`, `waits because …`.

| Difference | Answer |
| --- | --- |
| Fewer servers, less memory | important first; the rest waits |
| No virtualisation | machines wait; containers run, smaller distance is shown |
| Other processor | image for it, and databases from the export; otherwise waits |
| Other graphics card | runs without it, or waits |
| Other network or domain | addresses new, names mapped; applications that store their own address are named. The directory starts first: its own address, the records of its servers and services and the name service of every site are written anew before anybody asks it. With another domain it is set up anew, and its people and groups are taken over |
| Smaller disks | sparse; `download` and `cache` left out |

## 5. Test cases

| Level | Cases |
| --- | --- |
| 3 | rebuild killed at each step and started again |
| 8 | empty server of the same kind, a smaller one, another processor; from the terminal and from the first page; with two surviving servers, one of them ahead of the package; after break-in; backup made after the last package, then all controllers lost: this point is restored, also from Proxmox Backup Server; directory restored in another network, sign-in and every record right; subscribed to notices before, then told or asked to subscribe again |
| 9 | a person who has only the sheet finishes without help |
| 10 | a place offers an older, a foreign and a changed package |

Phase: one server N1 · several servers N2 · directory and secrets store in full N4 · after break-in, points without a record, directory in another network, notices and the yearly drill N5 · Proxmox Backup Server with its driver.
