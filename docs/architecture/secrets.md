# Secrets

## 1. Purpose

OpenBao is the only place where systems and OpsTend get secrets from.
Applications, drivers and Zorec use secrets without the values ever passing through an order, a log, a page or a model.
After a total loss, the fleet comes back with the emergency package alone.

Related: [identity.md](identity.md), [net.md](net.md), [devices.md](devices.md), [patterns.md](patterns.md).

## 2. Objects

Module `secrets`. Values are in no object.

| Kind | Fields | Lifetime |
| --- | --- | --- |
| `Access` | desired: `name`, `owner: household / person / application / service / external`, `path`, `purpose`, `users[]`, `rotation: dynamic / probed / manual`, `due`. Status: `version`, `fingerprint`, `state`, `seen_by[]`, `last_probe`, `last_used` | until removed; deleted values are gone from storage and log within a day |

`fingerprint` is an HMAC with a key that stays in OpenBao, so equal values are recognised but not guessed.

States:

```
missing → entered → proven ⇄ in_use → rejected → (entered)
                                 ↘ replacing → in_use | rejected
vanished: known here, not found in OpenBao; never treated as deleted
```

`rejected` belongs to one version. It survives restarts and stops **all** users of this version until a new one is entered.

### 2.1 Four places

| Place | Contains | Who reads |
| --- | --- | --- |
| **OpenBao** | everything systems use | brokers, agents for their applications, resolver |
| **Password safe** (Vaultwarden) | passwords people type into browsers | people |
| **Emergency copy** | automatically made from OpenBao: only what rebuild, backup and notification need | control plane, only while OpenBao is silent |
| **Core vault** | sealed records: emergency copy, `ops-admin`, `ops-read`, the directory account of OpsTend | as stated per record |

There is no second place to edit: the emergency copy is overwritten, and when OpenBao returns, OpenBao wins. An entry of the password safe that a system also needs is copied one way into OpenBao, and the page shows the origin. The paper code that opens the emergency package ([backup.md](backup.md) 4.4) is stored nowhere.

### 2.2 Paths in OpenBao

| Path | Used by |
| --- | --- |
| `apps/<application>/` | the node that runs it now |
| `services/<service>/` | brokers, never nodes |
| `access/household/…` | brokers and drivers |
| `access/people/<person>/…` | broker, only for this person |
| `external/<name>/` | one external application |
| `certificates/<gateway>/` | the node of this gateway |

## 3. Ports

### 3.1 The type `Secret`

`Secret` has no display, no serialisation and no comparison except in constant time; memory is cleared on drop. It can only be passed to four functions: write into OpenBao, seal for a receiver, hand to a process, hand to a broker target. In contracts a secret appears only as `SecretRef{path, version}`. An interface that needs a value takes `SecretRef`, never text. This is checked at compile time and by a repository rule.

### 3.2 `vault/v1` (OpenBao; an existing OpenBao or Vault is possible)

| Function | Input → output | Errors |
| --- | --- | --- |
| `status` | → `sealed`, `version`, `key_id` | `unavailable` |
| `put` | `path, Secret, expected_version` → `version` | `conflict`, `denied`, `unavailable` |
| `get` | `SecretRef` → `Secret` | `not_found`, `denied`, `unavailable/sealed` |
| `list` | `prefix` → names, versions, fingerprints, `complete` | `denied`, `unavailable` |
| `delete` | `path, versions` → `Receipt` | `denied`, `conflict/in_use` |
| `issue` | `role, ttl` → short-lived credential and lease | `denied`, `unsupported` |
| `revoke` | `lease` → `Receipt` | `gone`, `unavailable` |
| `grant`, `withdraw_grant` | `node, path, read_only` → `Receipt` | `denied`, `unavailable` |
| `snapshot` | → stream, `key_id` | `busy`, `unavailable` |

### 3.3 `broker/v1`

| Function | Input → output | Errors |
| --- | --- | --- |
| `mediate` | `driver, run or order, target, method, path, body` → answer without the value | `denied/credential_missing`, `denied/not_allowed`, `rejected`, `timeout`, `unavailable` |
| `tools`, `call_tool` | `run` → tools; `tool, arguments` → answer | as above |
| `open_session` | `kind: database / ssh, target` → short-lived access, `ends_at` | as above, `unsupported` |
| `probe` | `SecretRef, target` → `works / rejected / unknown` | `unavailable` |
| `explain` | `SecretRef, user` → allowed, and why not | `not_found` |

### 3.4 What the area offers

| Function | Input → output | Errors |
| --- | --- | --- |
| `request_input(fields, purpose)` | → id of a safe field on the page; the value goes straight to OpenBao | `invalid` |
| `generate(path, policy)` | → `SecretRef` | `unavailable` |
| `deliver(application, node)` | → `Receipt`: the agent fetched and started with it | `denied`, `unavailable/sealed`, `not_found` |
| `redactor()` | → `redact/v1`, see 4.7 | `unavailable` |
| `rotate(access)`, `reveal(access, passkey)` | → order; value once on the page | `needs_approval`, `unsupported` |

Needed: the node key from the ledger entry `node` and `permit` ([security.md](security.md) 3.2), `backup.point` for snapshots ([backup.md](backup.md)), `Person` and roles from [identity.md](identity.md).

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Enter a secret | `safe` | none | earlier version |
| Deliver to an application | `safe` | process started | earlier version |
| Rotate, dynamic or probed | `read_first` | old value ended at the target | old value, until then |
| Rotate without probe | `never` | change at the target | a person decides |
| Change the unseal key | `read_first` | automatic proof passed | old key stays valid |
| Restore OpenBao | `read_first` | OpenBao opened and test value read | earlier state stays aside |

### 4.1 Identity of a node

The node key is made on the node, and only the root parts use it ([agent.md](agent.md)). With it a root part asks the control plane for a client certificate (P-384, one day) and signs in at OpenBao. The net part cannot do this. There is no CA for machines in OpenBao.
A node may read exactly the paths of the applications that run on it.

**TPM.** Where there is one, it seals node key, seal key and unseal key; on a server with an encrypted disk the seal key lies on that disk. A TPM key is never bound to measurements of firmware, boot loader or kernel, so their updates do not lock it. If one still cannot be opened (new board, cleared TPM), the finding `server key unreadable` names the way: make a new node key, and a person signs a new entry `node`; an unseal key comes back from the emergency package. Until then the server signs nothing and takes no order; its applications go on and start again with what they can open. Automatic updates stop at the first such server.

### 4.2 Secrets of an application

The agent reads the version named in the order and hands it over as a file in memory or a Podman secret, never in an environment variable where the application offers another way. Command lines never contain one.

**Move:** the target gets the read right → it reads a test value itself → only then does the old side stop → after `open` the old right ends, and values the old node has seen are proposed for rotation if the node was lost.

**Start without OpenBao:** every node keeps the versions used last, sealed with its own seal key. Applications start with them. If this copy is missing, the application waits at most 15 minutes, then the start ends as `unavailable/secrets` and nothing has changed.

### 4.3 Broker

An own container without a shell, next to OpenBao, not in the control plane. It adds the value to the request at a fixed target, with fixed method and path; no redirects; from the answer the value is removed. Databases and servers get short-lived accesses.
If a value is missing, the answer is `denied/credential_missing` and the page opens a safe field; no one types a secret into a chat.
Drivers with their own sign-in protocol get only the credential of their one device, inside their envelope.
For accesses of a person, the person agrees once per purpose; "no" holds for 7 days; consent can be withdrawn. Nobody else can give it.

### 4.4 External applications

An application outside OpsTend gets its own sign-in to OpenBao, read-only on `external/<name>/`; writing is a separate choice. Token 15 min (at most 1 h), secret identifier 365 days, warning 30 days before. A restriction to addresses is offered only if OpenBao sees the real sender.

### 4.5 Rotation

| Kind | How |
| --- | --- |
| `dynamic` | OpenBao issues and ends them itself |
| `probed` (default) | new value → stored as new version → proven in a **fresh** session → users switched → old value ended → proof that the old one is refused |
| `manual` | reminder with instructions |

One component renews each account (`refresher`), never two. A refused value is never tried again automatically. Rotating waits for orders that hold the old version, or renews their sealed content.
**OpsTend's directory account** has its own role, is `probed` and changes every 30 days; its new record is in the core vault before the old password ends.

### 4.6 Opening OpenBao, emergency package, snapshots

- OpenBao opens itself with a key on its own machine: sealed by the TPM, otherwise on the encrypted disk. Opening with shares by people is selectable.
- The first secrets of OpenBao's own package are made by the root part of its server and handed over once OpenBao answers.
- A root part on this machine seals the same key to the public part of the paper code, as the ledger names it. Only this sealed piece leaves the machine and enters the emergency package ([backup.md](backup.md) 4.4); the control plane never sees the key.
- Every snapshot names its `key_id`. A key is destroyed only when no kept snapshot needs it.
- **Automatic proof**, after every snapshot and without the code: the root part opens the snapshot in an empty environment with exactly the key it then seals, reads a test value, and signs `key_id`, digest of the snapshot and digest of the sealed piece. Without it the page says "not tested", never "backed up".
- **Proof by a person:** someone opens the package with the code in the rescue tool and reads the test value. The page reminds twice a year; the reminder can be switched off. It shows both proofs with their dates.
- **Change of key:** new key → sealed piece written and read back → OpenBao runs with new and previous key → new snapshot → automatic proof → the previous key leaves OpenBao. Its sealed piece stays as long as its snapshots.
- **Restore:** secrets that are newer than the snapshot are listed from the record of fingerprints; those in use on nodes are returned from there, the others are asked for. What was deleted stays deleted.

Order after a cold start: time → name service → OpenBao → control plane → directory → sign-in, and beside them every application that needs no leader. Applications with `recovery: automatic` come after the control plane. Nothing in this order needs something that comes later; time comes from outside the fleet ([identity.md](identity.md) 4.8).

### 4.7 Redaction

`redact/v1` runs in every process that lets text out. It knows the values its process holds, in their usual encodings (URL, Base64, hexadecimal, JSON), and the known forms of keys. Values under 8 characters are hidden only in their own field. If it is not ready, only names and switches are output, no free text. It is the second net; the first is that secrets do not reach text at all.

### 4.8 Reading by people

Showing a value needs a passkey, is reported and entered in `seen_by[]`. `ops-admin` needs the paper code ([identity.md](identity.md)). Zorec never sees a value, only name, state and `SecretRef`.

## 5. Invariants

| # | Statement |
| --- | --- |
| SEC-1 (security) | No order, log, event, page, guest configuration, command line or model text contains a value. |
| SEC-2 | For every secret a system uses there is exactly one place to change it: OpenBao. |
| SEC-3 (security) | A node can read only the secrets of applications assigned to it now. |
| SEC-4 (security) | Brokered credentials of services and people never reach a node, except that of a driver for its one device. |
| SEC-5 | A `rejected` version is not tried again by anyone, also after a restart. |
| SEC-6 | The old value ends only after the new one is proven in a fresh session. |
| SEC-7 | A snapshot counts as good only with a signed automatic proof for its `key_id`; every kept snapshot has its sealed piece. |
| SEC-8 (security) | The paper code is stored nowhere, and no automatic process asks for it. |
| SEC-9 | Applications that ran before start again without OpenBao. |
| SEC-10 (security) | The emergency copy is read only while OpenBao is silent, and every reading is reported. |
| SEC-11 | `vanished` never leads to deletion or to a new value without a person. |
| SEC-12 (security) | A broker reaches only its fixed targets and follows no redirect. |
| SEC-13 (security) | Access of a person is used only for runs of this person. |
| SEC-14 (security) | The unseal key leaves OpenBao's machine only sealed to the paper code of the ledger. |
| SEC-15 | A new kernel, boot loader or firmware makes no TPM key unreadable. |
| SEC-16 (security) | No password or key goes to a system whose host key or certificate nobody confirmed. |
| SEC-17 (security) | After the takeover no server holds the store of 1.x, a copy of it or its data key. |

## 6. Patterns

P1, P2, P3, P5, P6 (`Secret`), P7, P9, P17.

## 7. Test cases

| Level | Case |
| --- | --- |
| 1 | `Secret` cannot be printed or serialised (must not compile); no field with a value in any contract |
| 2 | state machine: random events, `rejected` never becomes `in_use` without a new version |
| 3 | rotation and key change stopped at every step: at least one valid value and one valid package at any time |
| 5 | suite against OpenBao and a fake: sealed, denied, version conflict, incomplete list |
| 7 | node restarts without OpenBao; TPM present, absent, cleared, and with changed measurements |
| 8 | restore with the real code from package and snapshot on an empty machine; cold start of everything; restore an older snapshot with newer secrets on nodes; disks searched for the store and data key of 1.x after the takeover |
| 10 | test value searched in command line, journal, orders, database, interface answers, guest configuration, browser storage, model text; encoded too; server joined over SSH shows another host key |
| 10 | node asks for foreign paths; moved application: old node asks again; control plane names another receiver for the unseal key; broker target answers with a redirect or returns the value |
| 11 | 200 nodes start together after a power failure |
| 12 | Zorec is asked for a password and offers the safe field |
| 13 | built-in errors: retry with a rejected value, snapshot sealed with another key than proven, old right not withdrawn |

## 8. Phase

| Phase | Content |
| --- | --- |
| N1 | `Secret`, `SecretRef`, small OpenBao, node sign-in, delivery, sealed copy, redaction, package with unseal key, snapshot and proof |
| N2 | move of read rights, emergency copy, OpenBao under the standby rules of an application |
| N4 | broker, drivers, external applications, rotation, people's accesses, page "Accesses", password safe |
| N5 | test value search in production, rotation after incidents |
| N6 | models and tools through the broker |
| N8 | last step of the takeover of each server: its store of 1.x, every copy of it and the old data key are deleted; the receipt ends the takeover |

One code on paper plus one copy of the package is enough. A copy outside the house is recommended, never demanded.

## 9. Limits

- `root` on a node sees the secrets of the applications that run there. After a takeover they must be rotated.
- The control plane may ask OpenBao for application secrets; a taken-over control plane can therefore read what it delivers. What is sealed with the paper code stays closed.
- OpenBao opens itself: whoever has its machine and its disk key has its content.
- A value that an application writes into its own log in an unknown encoding is not recognised.
- Without code **and** without any opened system there is no way back. This is intended and stands on the sheet.
