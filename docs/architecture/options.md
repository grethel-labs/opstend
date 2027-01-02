# Choices

OpsTend starts with the safe form of everything. Where that form takes away something a person may want, the other one can be chosen here instead of being missing. Sections 2 to 6 loosen a default and follow the rule of section 1; 7 and 8 loosen nothing by themselves.

## 1. The rule for loosening

| Point | Holds for sections 2 to 6 |
| --- | --- |
| Default | the safe form |
| Who | a signed-in person with the right `admin`; never a rule, a program or Zorec |
| Risk | `serious`, whatever the effects say; passkey as in [security.md](security.md) 4.3 |
| Warning | one sentence says what can happen, before the button; the same sentence stays at the object |
| Visible | at the object and under Security, as long as it lasts |
| Back | one click, in force at once; a passkey only where a ledger entry ends or changes |

| Choice | Default | Section |
| --- | --- | --- |
| Full trust in a rented server | `managed` or `outer` | 2 |
| Proxmox without an agent | with agent | 3 |
| Own image for the entry | our image | 4 |
| Start with too little memory | refused, with remedies | 5 |
| WebDAV without TLS | refused | 6 |

## 2. Full trust in a rented server

A person may give a rented server the role `member` or `controller`, with the entry `node`. It can then be a deputy, take over applications and have a vote, like an own one.

**Warning:** "Whoever runs the computer under this server can read everything on it, copy it, and pause it."

- Never together with the role `outer`: what the internet reaches first holds no vote and no deputy's key.
- `automatic` is not offered on a server its host may pause ([agent.md](agent.md) 4.5); `ask` is.
- The preview lists the applications, volumes and keys it may hold from then on. Encryption of its disks is preselected.
- If rented servers would hold the majority of the votes, the preview says that the fleet then decides on foreign computers, and a finding stays.
- **Back:** new entry with the role `managed`; vote and deputy role move away first, keys are sealed anew without it, and a finding lists the secrets it knew, to be replaced.

## 3. Proxmox without an agent

A Proxmox server can be connected with an API token instead of an agent. Nothing is installed there. It is an `ExternalSystem` with the built-in driver `proxmox`, a pinned certificate, the token in the secrets store, and a node of the same site (`via`) whose agent makes each call. An entry `opening` with side `control` permits it.

| Roles of the token in Proxmox | Works |
| --- | --- |
| `PVEAuditor` | guests, storage, networks, firewall and its security checks are shown; findings; no change |
| and `PVEVMAdmin` | start, stop, restart, snapshot and rollback of guests |
| and `PVEDatastoreUser` | backups made by Proxmox |

The person picks a row, and the page shows the commands that create exactly this token. A token with other rights than the row gives a finding.

**The page lists what is missing** and offers the agent beside it: moving applications and recovery on another server, because nobody proves that a guest has stopped · envelope and check of the ledger on this server · updates and hardening of the system · changes with a timer that undo themselves · storage, rescue tool, start without the control plane. Its guests stay in mode `observe` or `maintain` ([apps.md](apps.md) 4.7); an agent inside a guest works as everywhere.
When an agent is added later, server and guests keep their identifiers, and the token is removed.

## 4. Own image for the entry

The gateway can run an own image, for example Caddy with further modules, instead of ours.

1. It is named by digest. A tag alone is refused (`invalid`).
2. It is fetched and started without network in the same envelope as ours: it must be Caddy 2, accept the configuration of this gateway (`validate`), and need no right beyond ours.
3. It passes the suite of the gateway: names, sign-in, closed paths, limits, real sender, certificates.
4. Only then the order changes anything: entry `package` with this digest, a switch as in an update, the former image as the way back.

**Warning:** "This program sees all published traffic. OpsTend does not update it."

- Updates are the person's: a new digest goes through all four steps. Flaws of the image are reported like those of any other, and closing at the gateway works as usual.
- Before an update of OpsTend the new configuration is tried against the image. If it fails, the gateway keeps the former configuration, and the page offers our image.
- A package never offers itself as the entry. A whole reverse proxy of one's own stays possible ([net.md](net.md) 4.2).

## 5. Start with too little memory

If a claim does not fit ([memory.md](memory.md) 1), a person can start the instance anyway. It takes a once-proof.

**Warning:** the need, what is free, and the list of applications and machines that may be ended for it, in the order of their rank.

- It holds for this one instance until it stops. After that, also after a restart of the server, it starts only if it fits, or a person decides again.
- The claim is counted in full, so nothing else is promised the same memory. Ranks, limits and the early guard stay as they are; `required` and OpsTend are never on the list.
- Its update and its move look for a place where it fits.

## 6. WebDAV without TLS

A `webdav` target with an address in plain HTTP is refused when it is entered, unless a person chooses it. **Warning:** "The password of this storage travels readable." Backups stay encrypted either way. A target reached over the internet needs TLS in any case.

## 7. Another provider for a place

The places are secrets store, sign-in, source of people, names, certificates, time, messages, flaws, models, backup target, VPN and entry. One page shows what fills each place, and whether OpsTend itself uses it. An exchange is one `noticeable` order, or `serious` if an effect is:

preview with every consumer and with what cannot come along → new provider beside the old one → same suite as ours → copy → `bind` one consumer after the other ([apps.md](apps.md) 4.8) → check → switch.

Until the switch the old one serves, and a failure goes back to it. Afterwards it rests 14 days, the source of people 30, as the way back.

## 8. What the CA for inner names may vouch for

| Choice | Names and addresses |
| --- | --- |
| Own zone (default) | the fleet zone and the home ranges of the sites |
| All private ones | also every private network and the endings `.internal`, `.local`, `.home.arpa` |
| Only these | exactly the names and addresses of today |

The limit stands in the CA as critical name constraints, so its stolen key cannot pose as a public website. It may make no further CA. Kinds of devices on which nobody tried it are named on the page where the CA is handed out (iPhone, Mac and Android unproven). Another choice means a new CA, and is therefore `serious`.

## 9. Invariants

| No. | Invariant |
| --- | --- |
| OPT-1 (security) | No rule, program or Zorec makes a choice of sections 2 to 6, and none is made without its warning |
| OPT-2 | A choice that is in force stands at its object and under Security |
| OPT-3 (security) | No server has the role `outer` together with a vote or a deputy role |
| OPT-4 (security) | A Proxmox server without an agent gets no call beyond the row a person chose |
| OPT-5 | Nothing that needs a `StopProof` is offered for a guest of a Proxmox server without an agent |
| OPT-6 (security) | An own image of the entry runs only with the digest from its entry, and only after the suite of the gateway |
| OPT-7 | One permission to exceed the memory starts one instance once |
| OPT-8 | An exchanged provider ends only after every consumer has used the new one |

## 10. Test cases

| Level | Cases |
| --- | --- |
| 2 | each choice of 2 to 6 by rule, program and Zorec: refused; role `outer` with vote or deputies: refused; list for 5 equals the order of ending |
| 3 | exchange of a provider killed at every step |
| 5 | Proxmox with each of the three rows: what is offered works, what is not offered is refused by Proxmox too; entry suite with our image and one with a further module; public name signed with the CA of 8 refused by browsers and OpenSSL |
| 6 | rented voter paused and resumed: no second leader, no second instance |
| 7 | start with too little memory, then pressure: only what was listed ends; restart of the server |
| 8 | rented server to full trust and back; Proxmox by token, then with agent, same identifiers; update of OpsTend with an own image that refuses the new configuration; secrets store, sign-in and source of flaws exchanged and back |
| 9 | a person says in own words what each warning means; by hand on iPhone, Mac, Android and Windows: install the CA of 8, a name inside opens, one outside is refused |
| 10 | own image by tag, without Caddy 2, with another capability, that calls out while it is checked; WebDAV by plain HTTP over the internet |

## 11. Phase

| Phase | Arrives |
| --- | --- |
| N1 | common rule, start with too little memory |
| N2 | full trust in a rented server |
| N3 | Proxmox without an agent |
| N4 | own image for the entry, WebDAV without TLS, exchange of providers, limits of the CA |
| N5 | the entries of 2, 3 and 4 are enforced at the servers |
