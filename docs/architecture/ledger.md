# The ledger in use

The ledger is the signed book of everything large that a person allowed. Every server holds it and checks it itself.
This file says how it behaves when keys are lost, servers are silent or two books exist. Types and who signs: [security.md](security.md) 2.2 and 4.3. Bytes: [formats.md](formats.md).
Invariants PRT-3, PRT-4, PRT-7 and PRT-16 to PRT-18 of [security.md](security.md) 5 belong to it.

## 1. Who holds what

- Every server holds the signed part of **every** entry, and so can check the whole chain.
- It holds the full content of entries that concern it, and of all `key`, `node` and `close` entries: a server must be able to check receipts, recipients and keys of every other one.
- A server that was told an older state than it has refuses. What it was **not** told, it cannot know. So closing counts as done on a server only when that server has signed its new highest number; page and command line show who has not, and the command line asks each server directly.
- A `key` or `close` that it does not fully understand makes a server refuse the whole addition with `too_old`; its present state stays valid. Of any other type, only the thing concerned stays closed.
- Entries end on a day announced beforehand, never at a boot and never with an unsafe clock.

## 2. Keys and the code

| Act | Passkey or command line key alone | Code |
| --- | --- | --- |
| Suspend a key | at once | at once |
| Lift a suspension | never | at once, in a server's terminal |
| Add or remove a key | only together with the code | alone: after 48 hours |
| Revoke a waiting request made with the code | once per request | always |

- **A request with the code alone** waits 48 hours. Each server counts them from its own receipt with its own clock, and sends the message itself on every channel it has.
- A passkey that is not suspended can revoke it **once**. The same request, repeated with the code in the terminal of a server, cannot be revoked by any passkey; its 48 hours start anew.
- **While a request waits**, no passkey signs an entry that opens or trusts anything, and no once-proof. Closing and suspending stay possible.
- **A server whose ledger was empty** takes over everything up to and including the `node` entry that carries its own key, without waiting; signatures are checked as always. It trusts the whole chain through its fingerprint at that moment anyway, and gets keys only from older servers, which count their own 48 hours. This holds for joining and for a rebuild. The ledger sees it by itself; no caller can claim it.
- With an unsafe clock the 48 hours stand still.
- An emergency account gets serious rights by registering a new key with the code (assumption A7).
- Passkeys kept in an application of this fleet do not count as a second key, and the page warns.

So a thief with an unlocked phone can disturb, but neither take over nor lock out the owner.

## 3. New history

A new history begins when a fleet is restored from an older state or without its majority. It needs the code.

1. The tool collects the ledger ends of every server it reaches. They are signed by persons, so each can be checked.
2. It continues the longest valid chain. Ends that differ are shown line by line.
3. The entry `key` names the collected ends and, by its `previous`, its fork point.

| A server that gets it | Does |
| --- | --- |
| stands at the fork point or before it | fetches what is missing, accepts |
| stands behind the fork point, on another branch | accepts; **keeps every `close`, every suspension and every removal or replacement of a key it knows**; its other later entries count as closed until a person confirms them again; it hands them all over for that |
| knows a newer code than the one that signed | refuses, asks a person |
| knows no such fork point | refuses, asks a person |
| knows the same counter with another start | refuses both, asks a person |

Kept `close` entries are written into the new chain, signed again in the first confirmation. Until then the server honours them from its own store.
Run rights after a new history: [kernel.md](kernel.md) 4.3.

## 4. One confirmation for several servers

1. Collect the random values of all servers concerned.
2. One signature covers the sorted list of server, content and value, and the plan. It is also the approval, so the person confirms once.
3. Each server redeems its part **at once** into a stored permission: this content, this order, once. The 5 minutes end there; a restart afterwards changes nothing.
4. The step uses the permission up when it starts, at any place in the order.

If a value expired before it was redeemed, nothing has happened, and the page asks again.
If the order needs a ledger entry **and** a once-proof, one touch signs both ([formats.md](formats.md) 3.2). Each server gets the part it checks: the entry, its grants, or both.

### 4.1 Deleting while a server is silent

Silent is a server without an answer to `challenge`, or `reachable: no` at the preview. Found only at `challenge`, it changes the plan: `conflict/changed_since_plan` with the new preview; nothing has been signed.

| Step | Type, rule |
| --- | --- |
| 1 Preview | `Change::Delete` with `keep_data: false`; effect `deletes {final}`, so `serious`; obstacles first: holds, points, consumers. The plan has a `LedgerDraft` of type `close` with `delete {volumes[], repositories[]}` **instead of** once-proofs, for all servers of the order, and names the silent ones |
| 2 Confirm | the passkey signs the entry, whose `plan` makes it the approval; `Proof::Ledger` |
| 3 Start | `submit_order` or `approve_orders` stores approval and entry in one, then `start_order` |
| 4 A server that answers | `append_ledger` to the agent → `NodeOrder` with `ProofRef::Entry` → the agent builds its `DeletePermit` from the entry, compares mark and holds → deletes (turning point) → receipt |
| 5 The silent server | its part is a sub-order in `waiting(node)`, with the same entry as proof; the main order ends and names it in `left_to_do` |
| 6 It returns | `hello`, missing entries, then the step as in 4, without a new question. "Gone already" is success |
| It never returns | a person declares it dead; the sub-order ends, its certificate and keys are void |

The object stays visible as `deleting` until every server has signed its receipt. The entry permits exactly these things, under their marks, and nothing that a later order put there.
A `branch` also needs its own verified point ([storage.md](storage.md) 4.4), which each server checks itself.
**Other acts** on a silent server become an order of their own, with a new confirmation when it is back.

## 5. Joining and first setup

### 5.1 A server joins

| Step | Type, rule | If it stops here |
| --- | --- | --- |
| 1 Invite: a person chooses site and role, never the joining machine; the page shows a code with the fingerprint of the first ledger entry | `put_invitation`; works once, for 30 minutes, and permits nothing by itself | the code expires; one made by an order also ends with that order |
| 2 On the machine: the signed file checks itself and the system, makes the node key | nothing is changed but its own files | inventory list backwards |
| 3 `join`, signed with the new node key | `use_invitation`; the page shows fingerprint and facts of the machine | as 2 |
| 4 Preview | `Change::Create` of a `Node`; effect `admits_node {node, role, deputies[]}`, so `serious`; a `LedgerDraft` of type `node` for it, and one for each server that gets a new deputy | decline |
| 5 One confirmation covers all these entries | `Proof::Ledger`; `submit_order` stores order and entries in one. **Turning point** | – |
| 6 The machine gets the ledger, checks it from the first entry against the fingerprint of its code, finds its own key and role, stores it | otherwise it refuses and undoes itself | the order waits for it, then `halted` with `resume` and `server_gone`; `close` ends the entry |
| 7 Link key and seal key signed by the node key; `hello`, `capabilities` | `server-keys`; others accept them by the entry `node` | repeat, `read_first` |
| 8 Protection, desired state, two local accounts, directory | `put_desired`; [identity.md](identity.md) 4.5; the same preview named them | repeat; root sign-in goes off last |
| 9 Servers it is deputy for reseal their keys for it | `reseal` ([backup.md](backup.md) 3.3), recipients from the ledger | repeat |

Until the first key of a person exists, the word of the control plane signs step 5 ([security.md](security.md) 4.3).
If an empty disk is to be prepared as well, that is a second order: only a server of the ledger can give a random value.

### 5.2 First setup

- A fresh installation listens only on its own server. Over the network it answers nothing but the setup code shown in the terminal; the code is void after the first account.
- If the page of a rented server can be reached from the internet, a finding says so and offers the VPN or a list of permitted networks.
