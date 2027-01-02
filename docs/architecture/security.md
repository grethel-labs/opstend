# Security

## 1. Purpose

Every running thing stands in an envelope with ten closed sides, and each hole in it is an opening with a name, a reason and an owner.
Large openings count only when a person has signed them in the ledger; each server checks this itself.
OpsTend probes its own protection and says "not judgeable" instead of guessing.

Related: [agent.md](agent.md), [net.md](net.md), [identity.md](identity.md), [secrets.md](secrets.md), [backup.md](backup.md), [ops.md](ops.md), [ledger.md](ledger.md), [formats.md](formats.md) (bytes).

## 2. Objects

| Kind | Fields | Written by | Lifetime |
| --- | --- | --- | --- |
| `Opening` | `subject (application, machine, program, node), side, target, direction, size: small / large, reason, source: package / person, until, ledger_no`; status `state: wanted / open / suspended / closed, last_used` | orders; status `security` | with its subject, or `until`: programs and commands 90 days by default and 12 months at most, below the minimum distance 90 days at most |
| `LedgerEntry` | 2.2 | store commands with `entries[]` only | for ever |

Envelope status is a field of `Instance`, `Machine` and `ExternalSystem`: `envelope {state: normal / narrowed / quarantine, distance per neighbour, gaps[], probe {verdict: holds / leaks {sides} / unknown, at}}`. For `unknown` the page writes "not judgeable".

### 2.1 The ten sides

| Side | Closed by default means | Openings are for example |
| --- | --- | --- |
| kernel | user namespace, no extra rights, system call filter, own MAC profile, read-only image | named capability, nested containers |
| network in | nobody reaches it | neighbour, home, internet |
| network out | nobody is reached | named host with purpose, home, internet |
| data | own volumes only | data of another application, read or write |
| secrets | none | service connection, credential |
| identity | no right at OpsTend, no access to the secrets store | access of a program to the control plane ([api.md](api.md) 2) |
| devices | none | shared graphics card, USB, network card |
| resources | limits for memory, processor, tasks, disk | higher limit |
| control | no runtime socket, no management network, no commands | driver to exactly one device; commands on a server |
| origin | signed image by digest, publisher known | unknown publisher |

The **baseline** of these sides is part of the agent. Only root can loosen it, in a file on the server; the page then says "loosened on site". An unknown field is a missing side, and a missing mandatory side means distance 0.

### 2.2 Ledger entry

A numbered chain in which each entry holds the digest of the one before. Bytes, signatures and `content` of each type: [formats.md](formats.md) 3 and 4.

| Type | For | Signed by |
| --- | --- | --- |
| `key` | human keys, paper code, client CA for OpenBao only, new history, "server B replaces A" | 4.3 |
| `node` | node key, site, role, vote, `deputies[]` | passkey |
| `site` | home ranges, names, time sources, number range of the directory | passkey |
| `publisher` | 2.3 | passkey |
| `account` | person, server group, SSH key, uid, primary group, home folder, shell ([identity.md](identity.md) 4.5) | passkey, in the click that adds the person |
| `device` | VPN device of a person, physical device given to a subject | passkey |
| `opening` | subject, side, target, end; publications ([net.md](net.md) 4.3; to an address also its `target_check`), access of programs, commands (4.1) | passkey |
| `package` | rights beyond the signed small ones; foreign or self-built package | passkey |
| `test` | attack rehearsal: own targets, duration | passkey |
| `close` | the number that ends, for a server also whether it is dead, or data to delete; final | passkey |

**Keys of a server.** `node` names only the node key. The link key and the seal key are signed by the node key and appear in no entry, so they can change every 90 days without a person. `key` never names a server key and never a CA for servers.

### 2.3 Trust points

Changing what the fleet believes is always a recorded change of type `publisher`, with `content.kind`:

`package_publisher`, `package_source` (repository of a base system), `trust_anchor` (CA of the directory), `data_source` (address and key of the vulnerability service), `backup_target` (address and identity, also the note box).

## 3. Ports

### 3.1 Needed

| Port | Functions |
| --- | --- |
| `Enclosure` (agent) | `apply, read, probe, tighten` |
| `Verifier` (crate `crypto`) | `verify(purpose, digest, signature)` → valid or `rejected/signature`, by the steps of [formats.md](formats.md) 3 |
| Store | `append_ledger`, `submit_order`, `approve_orders` |
| net | `trace_path`, `reach_change`, switch per subject |
| secrets, backup | rotate; point before the suspicion, hold |

### 3.2 Offered

| Function | Input → output | Errors |
| --- | --- | --- |
| `verify` | `entries` → ledger state | `rejected/signature`, `conflict`, `too_old` |
| `covers` | `effects, state` → `free / entry / proof_needed`; pure, same code in agent and control plane | – |
| `permit` | `opening` → `LedgerPermit` | `needs_approval`, `gone` |
| `draft` | `change` → entries to sign, in plain words | `invalid` |
| `distance` | `runtime, place, target` → 0 to 4, with gaps; pure | – |
| `compare` | `old, new openings` → `same / narrower / wider` | – |
| `narrow`, `quarantine` | `subject, reason` → receipt; `origin: tighten` | `busy`, `unavailable` |
| `evidence` | `subject` → stored facts with digest | `unavailable/exhausted` |

`LedgerPermit` and `OnceProof` have private constructors and are not deserialised.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Add an opening | `safe` | entry written | `close` |
| Close, narrow | `safe` | – | person opens again |
| Register the first passkey | `read_first` | entry `key` | remove with the code |
| Probe | `safe` | – | – |
| Quarantine | `safe` | – | person releases |
| Attack rehearsal | `never` | start | barrier ends it |
| Change of a suite | `read_first` | "mandatory" | earlier stage before it |

### 4.1 Small and large openings

| Small: signed rights of a package from a known publisher | Large: always a person |
| --- | --- |
| own ports to neighbours or home | anything the internet reaches |
| named internet hosts, `*.name` with a purpose | whole internet or whole home network |
| connection to a service the package names | network card of the host, devices except a shared graphics card |
| shared graphics card | nested containers, extra kernel rights |
| | data of another application, rights at the control plane |
| | unknown publisher, anything below the minimum distance |
| | a new or wider access of a program; commands on a server |

**Commands on a server** are one opening with subject `node` and side `control`: `mode (confirm / read_free / all_not_blocked), for: chat / console, changing: window / once_proof / until_end`. It is signed once per server.
Without a proof for changing, a command runs only behind the two barriers for reading ([commands.md](commands.md)); so reading needs no further proof. For changing ones, `window` (default) takes one once-proof for 30 minutes and then a click per command, `once_proof` one per command, `until_end` none until the opening ends. A console session takes one once-proof and at most 30 minutes, unless `until_end` covers `console`. Clicks: [zorec.md](zorec.md) 4.4.

An opening of an application belongs to the application, and only its `live` instance inherits it. Trials reach only targets named for trials (assumption A6).

### 4.2 Distance

0 open · 1 thin container · 2 own kernel (machine) · 3 another server · 4 another site. The lookup table takes runtime and place, per neighbour and for server and control plane. Ways to home, internet and foreign data stand beside it as yes or no. The smallest value counts.

| Subject | Minimum |
| --- | --- |
| Known publisher, not reachable from the internet | 1 |
| Foreign or self-built | 2 to server and neighbours |
| Reachable from the internet without sign-in | 2 to everything else, no way to home |
| Build, AI tool with commands | 2, and 2 to any signing key |
| Gateway to secrets store | 2 |
| Vault | 3 to the source, 4 to the control plane |
| Trial and real data | never the same volume |

**An AI tool gets at most two of three:** private data, foreign content, a way out.

Modes: *House* (default), *Strict* (minimums fixed, command line key beside the passkey), *Lab* (looser, with an end date, never on a server with real data).

### 4.3 Who signs

| Proof | Valid for | When |
| --- | --- | --- |
| Passkey, or command line key (ML-DSA-65) | all types but `key`; once-proofs; **suspending** a key; detaching | at once |
| Passkey **and** code | `key` | at once |
| Code alone | `key` | after 48 hours. At once on a server that joins, for entries up to its own `node` entry ([ledger.md](ledger.md) 2) |
| Control plane | everything but `key`, **only until the first key of a person** | at once; shown as "distance 0 to the control plane" |
| System | suspending an opening, never ending it | at once |

- **First key of a person** (passkey or command line): confirmed in the terminal of the first server, whose agent then signs the entry `key` with the node key of entry 1, beside the code and the new key. Every other server checks that against the fingerprint it joined with and accepts at once; without it, the entry counts as code alone. It then signs the initial stock in one confirmation.
- **One signature** covers the whole chain up to its entry, and the page lists **every** entry not yet signed. Entries that end soon stand on one page and are renewed with one confirmation.
- **Signing name:** signatures are made only under `sign.<zone>` ([net.md](net.md) 4.2). Signing passkeys belong to exactly this name, and every server checks it.
- **The code beats the passkey**, a new history keeps every known `close`, and one order needs one touch, also on several servers and for entry and once-proof together: [ledger.md](ledger.md).
- **Leaders and votes** are signed by the controllers themselves: leader grant and `voter_roster`, [kernel.md](kernel.md) 4.3.
- **Once-proofs** are demanded where [contracts.md](contracts.md) 5 says `once`, and for attaching a detached server (code).
- The code is entered in the rescue tool or a server's terminal; the one exception is [recovery.md](recovery.md) 1. A missing or damaged entry closes only its own thing.

### 4.4 The outer machine

A role for one or two servers per site: a rented server, which is preferred, or an own virtual machine.

| Rule | |
| --- | --- |
| Runs there | the gateway, and our checked applications that the internet reaches **without** sign-in |
| Alternative for them | an own machine at home that only the gateway reaches |
| Stays at home | every application behind sign-in |
| Foreign or self-built software | in its own machine, never beside the gateway |
| It reaches | the published targets, and as a blind relay the controllers, for agents and each other, and VPN packets between their two ends; all stays encrypted end to end. Nothing else |
| It never has | vote, deputy role, backup key, foreign credential, directory membership, the signing name or a certificate for it |
| No room for a machine | refused; a person may accept the smaller distance for 90 days |

### 4.5 Self check

- **Probe:** from inside each envelope after every start and daily, towards server, neighbours, home, internet, secrets store. Each target must first answer from a permitted place. A restart or an update of kernel, runtime or filter makes it stale.
- **From outside:** monthly a second server, if there is one, tests ports, TLS and known flaws with a fixed list. Each hit is repeated before it is reported.
- **Decoys:** an `Access` with purpose `decoy`, and a decoy person. Only the **use** of the secret counts, and it is certain.
- **Attack rehearsal** (later): needs entry `test`, own proven targets, and a barrier outside the tested machine. A model proposes, fixed rules limit.

### 4.6 Narrowing and break-in

| Sign | At once, without asking |
| --- | --- |
| Exploited flaw in something the internet reaches | close at the gateway ([ops.md](ops.md) 4.5) |
| Probe says `leaks` | narrow that side |
| Unusual way out | narrow to known targets |
| Decoy used, or foreign program with root rights | quarantine: no network, processes frozen, data and memory kept |
| Signature or chain contradiction | refuse, message "now" |

Programs and Zorec may tighten at most a tenth of all openings per hour; above a third of all targets everything stops and a person decides. Directory, name service, secrets store and the whole gateway are only proposed, with one button.

**Break-in**, one order with eight steps: hold → preserve evidence and points → replace accesses the subject could see → look for the same sign elsewhere → build anew from a signed image → data from before the first sign → open again after a probe and a person's word → report. If the control plane itself is suspected, only `rebuild --after break-in` helps.

### 4.7 Cryptography

| Use | Suite |
| --- | --- |
| TLS 1.3 between own programs | X25519MLKEM768, mandatory, no fallback |
| Signatures inside the fleet | ML-DSA-65 |
| Releases | Sigstore **and** ML-DSA-65 made at a second place; root key offline, SLH-DSA as spare |
| Sealing | age with ML-KEM-768 and X25519, AES-256 or ChaCha20 |
| Web certificates, client CA | ECDSA P-384, until browsers and OpenBao accept more |
| Passkeys | ES256, EdDSA, RS256 |
| Digests | SHA-384; SHA-256 where a format prescribes it. Pure crates compute them with `sha2` |
| API tokens | 256 random bits, stored as a digest |

One crate holds everything that uses a key. The **receiver** sets the minimum suite. A change runs: understand → trust both → sign both → mandatory → remove. A late server has 90 days; an old chain is then valid 12 months, only for renewing.

**Releases:** nothing below the safety floor starts. The blocklist has its own key, only warns for system services, and replaces at most a third of the running programs per day.

## 5. Invariants

All are security invariants.

| No. | Invariant |
| --- | --- |
| PRT-1 | Without opening, every side of an envelope is closed |
| PRT-2 | The target server refuses a large opening without a valid signed entry, whoever asks; a signature under any other than the signing name is none |
| PRT-3 | Changing, removing or reordering one entry is detected, also by a server that lacks its content |
| PRT-4 | The control plane cannot sign `key` |
| PRT-5 | An unknown side, type, field or operation is never free |
| PRT-6 | Automatic steps only make the set of openings smaller |
| PRT-7 | An entry that a person closed never opens again on a server that knows the `close`, also under a new history |
| PRT-8 | Every confirmation shows all entries it signs |
| PRT-9 | A failed check gives `unknown`, never `holds` |
| PRT-10 | Trials, kept and branch instances inherit no opening |
| PRT-11 | The outer machine holds nothing of 4.4 "never has" |
| PRT-12 | A connection without hybrid key exchange between own programs fails |
| PRT-13 | Membership in a directory group alone never gives root |
| PRT-14 | A trust point changes only with an entry |
| PRT-15 | A command without a proof for changing leaves the server unchanged, whatever its text is |
| PRT-16 | No number of passkeys keeps the holder of the code out for longer than twice 48 hours |
| PRT-17 | A once-proof permits on each server only its own content, and once |
| PRT-18 | Every server can check a receipt and a seal key of every other server from its own copy of the ledger |

## 6. Patterns

P1, P2, P5, P6, P7, P8, P9, P13, P16, P17.

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | `LedgerPermit` has no public constructor; one crypto crate |
| 2 | random ledgers and forks: every known `close` survives, equal counter with other start is refused; `narrower` is a true subset; distance never rises by adding an opening |
| 4 | the examples of [formats.md](formats.md) 11; entries of every earlier format and suite, with each passkey algorithm |
| 5 | envelope suite per runtime and MAC system |
| 6 | entry arrives late or out of order; new history reaches servers ahead of and behind the fork; once-proof over three servers, one back after two days |
| 7 | each side attacked from inside; firewall of guests switched off gives distance 0 |
| 8 | first passkey, lost phone, stolen phone that suspends the other key and revokes the code request, new code, break-in with eight steps; initial stock of a 1.x fleet confirmed once |
| 9 | a person recognises a foreign entry in the confirmation |
| 10 | `forged-control/v1`: 15 orders of a hostile control plane, each refused, with a permitted counter-check. Among them: change only FreeIPA and become root, foreign backup target, foreign CA, changing command labelled as reading, replayed proof, older ledger, withheld `close` (shown as not confirmed), hidden entry, lower suite. Hostile outer server: signature collected under its name |
| 13 | built-in errors: signature not checked, subset reversed, probe always `holds` |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | baseline, ten sides, distance table, crypto crate; ledger with the word of the control plane; agents log what they would refuse |
| N2 | `node`, roles, deputies |
| N3 | own machines, outer machine |
| N4 | `opening` for publications, format and check in place; **not enforced**, and the page says so |
| N5 | passkeys, commands, one confirmation of the whole stock, enforcement, probe, outside check, decoys, break-in |
| N6 | pages, Strict mode |

Attack rehearsals come after N6.

## 9. Limits

- Root on a server, or the host of a rented one, controls what runs there.
- A passkey signs what the page shows; a hostile page can show something else. Only the command line computes the content itself.
- Passkeys and web certificates are not quantum-safe; the page says so.
- A control plane can withhold a `close` from a server; whoever closes sees it.
- Who holds the code can sign everything after at most 96 hours.
- A container shares the kernel with its server; distance 1 does not stop a kernel flaw.
- The probe under every MAC system, and sudo bound to an SSH session, are (unproven).
