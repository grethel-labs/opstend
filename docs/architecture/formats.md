# Formats

The bytes of everything that is signed, sealed, or read by a program other than its writer.
The rescue tool, the agent and the control plane are built apart and must read the same bytes, also decades later.
What the fields **mean** stands in the file of the area; the types stand in [contracts.md](contracts.md).

## 1. Values

All signed data is **canonical JSON**: RFC 8785, with a smaller set of values.

| Value | Form |
| --- | --- |
| Number | integer between -(2^53 - 1) and 2^53 - 1; no fraction, exponent or minus zero. Anything larger is text |
| Absent | the name is missing; `null` is refused |
| Text | UTF-8, kept as it is, never normalised; a lone surrogate is refused |
| Object | names sorted by UTF-16 units; a name twice is refused |
| Time | text, UTC, whole seconds: `2030-01-02T03:04:05Z` |
| Bytes | text, base64url without padding |
| Digest | text, `sha384:` and 96 lower-case hex digits; images keep their `sha256:` |

The verifier reads the object, refuses what this table forbids, writes it again in canonical form and computes over that. Unknown names stay in, so they are covered. Whether they are allowed is decided afterwards: in orders and proofs never, in ledger entries shown as "not understood", which closes the thing concerned.

## 2. Digests with a purpose

`D(purpose, object)` = SHA-384 over `opstend:` + purpose + `:v1`, one zero byte, and the canonical JSON of the object.

A signature is always made over such a digest, so one made for one purpose never fits another.

| Purpose | Object | Signed by |
| --- | --- | --- |
| `ledger-entry`, `ledger-body` | 4 | person; the body through the entry |
| `once-proof`, `once-content` | 5 | person; the content through the proof |
| `joint` | 3.2 | person |
| `approval`, `plan` | 5, 6 | person; the plan through the approval |
| `node-order` | 6 | leader |
| `receipt`, `log-head`, `held-entry`, `server-keys` | 6, [agent.md](agent.md) 2 | node key |
| `leader-grant`, `voter-roster` | [kernel.md](kernel.md) 4.3, [contracts.md](contracts.md) 6 | controllers |
| `lease`, `may-start`, `renew` | [contracts.md](contracts.md) 2.4, 4 | leader |
| `rights-report` | [contracts.md](contracts.md) 4 | node key |
| `key-file`, `secrets-file` | 8 | node key of the source |
| `start-package`, `start-label` | 8 | node key of the leader |
| `unseal-proof` | 8 | node key of the server that runs OpenBao |
| `package` | 9 | publisher |
| `key` | `{alg, public}`; gives the identifier of every key | – |

A new purpose is a new row here.

## 3. Signatures

Everything signed travels as `{signed, signatures[]}`; a ledger entry also has `body`. `signed` holds the fields of the type in [contracts.md](contracts.md) 2 and, always, `format` and `fleet`.

| Field of a signature | Meaning |
| --- | --- |
| `signer` | identifier of the key, `D("key", …)` |
| `method` | `passkey`, `command_line`, `code`, `node` |
| `alg` | `ES256`, `EdDSA`, `RS256`, `ML-DSA-65`; must equal the one stored with the key |
| `value` | the signature as made |
| `authenticator_data`, `client_data_json` | passkey only: the exact bytes the browser returned |
| `joint` | only if one touch signed a ledger entry and a once-proof: 3.2 |

`command_line`, `code` and `node` sign the 48 bytes of the digest with ML-DSA-65 (FIPS 204, pure, empty context).

### 3.1 Passkey

The **challenge** is the 48 bytes of the digest. The key is stored in the ledger with `public` (COSE key), `alg`, `credential_id`, `rp_id` and `person`.

| COSE number | Name | Signature value |
| --- | --- | --- |
| -7 | `ES256`, P-256, uncompressed | ASN.1 DER |
| -8 | `EdDSA`, Ed25519 only | 64 bytes |
| -257 | `RS256`, at least 2,048 bits | PKCS #1 v1.5, not wrapped |

`rp_id` is the **full signing name** ([security.md](security.md) 4.3), never the domain above it. A passkey made for signing is never used for sign-in, so no sign-in challenge can become a signature for the ledger.

A server checks, in this order (WebAuthn Level 3, 7.2):

1. `signer` is known and was valid at this place of the ledger; `alg` and `method` are the stored ones.
2. `client_data_json`, read as UTF-8 JSON: `type` is `webauthn.get`; `challenge` is the base64url form of the digest it computed itself; `origin` is `https://` + `rp_id`; `crossOrigin` is absent or false, `topOrigin` absent. Other names are ignored, as the standard demands.
3. `authenticator_data`: the first 32 bytes are SHA-256 of `rp_id`; flags "user present" and "user verified" are set; "backed up" only together with "may be backed up".
4. `value` fits the stored key over `authenticator_data` followed by SHA-256 of `client_data_json`.

The signature counter is stored and a step back gives a finding, no refusal: servers see signatures in different order, and many devices always send zero.
`rp_id` stays with the key, so old signatures can still be checked after the name has changed.

### 3.2 One touch for a ledger entry and a once-proof

An order may need both, for example when a server leaves and its data is deleted. The person still signs **once**, over `D("joint", {ledger, once})`:

- `ledger` is the digest of the last new entry, the new head of the chain;
- `once` is the digest of the once-proof (5), which holds the sorted list of all grants.

The signature carries these two digests in `joint` and stands, byte for byte the same, under the entry **and** under the once-proof. Whoever checks one of the two:

1. `joint` has exactly these two names, and the one for this purpose equals the digest it computed itself;
2. then it checks the signature over `D("joint", joint)`, as in 3.1.

For every purpose but `ledger-entry` and `once-proof`, a signature with `joint` is refused. Each server gets only the half it needs and sees of the other one a digest. A once-proof or an entry from another confirmation never fits.

## 4. Ledger entry

`{signed, body, signatures[]}`

| `signed` | |
| --- | --- |
| `format, fleet` | `ledger/v1`; fleet |
| `history` | `{counter, digest}`. `digest` is the digest of the `key` entry that began this history; in that entry itself it is missing |
| `no, previous` | number, and digest of the entry before; missing in the first |
| `entry_type` | [security.md](security.md) 2.2 |
| `body` | `D("ledger-body", body)` |
| `until` | optional end |
| `plan` | optional: the plan this signature approves at the same time |

`body` is `{salt, subject, content}`, without `subject` if it concerns the whole fleet; `salt` is 16 random bytes, so nobody can guess a hidden body from its digest.

- **Digest of an entry** = `D("ledger-entry", signed)`. Signatures are not part of it.
- **Every server gets `signed` of every entry**, so it can check the whole chain. It gets the `body` only of what concerns it, and of all entries `key`, `node` and `close`.
- **A signature hangs on the last entry of what the person confirms** and covers every entry before it, because each holds the digest of the one before. An entry counts only once it or a later one is sufficiently signed for its type.

### 4.1 Comparing histories

| Seen | Meaning |
| --- | --- |
| Higher `counter`, entry `key` signed as [security.md](security.md) 4.3 demands | new history; its `no` and `previous` name the fork point |
| Same `counter`, other `digest` | two restorations at the same time: refuse, ask a person |
| Lower `counter` | old: refuse |

`body.content.new_history.ends[] {node, no, digest}` lists the ledger ends collected before. What a server does with its own later entries: [ledger.md](ledger.md) 3.
Epochs, terms and stored states carry the same pair `{counter, digest}`.

### 4.2 Content by type

| Type | `content` |
| --- | --- |
| `key` | any of `add[] {key, method, alg, public, credential_id, rp_id, person}`, `suspend[]`, `resume[]`, `remove[]`, `code {open, sign, last_six}`, `client_ca`, `new_history {ends[]}`, `replaces {old, new}` |
| `node` | `key, site, role, deputies[], voter` |
| `site` | `ranges[], names[], time_sources[], id_range` |
| `publisher` | `kind, name, key or address, identity` |
| `account` | `person, servers, sudo, ssh_keys[], uid, primary_group, home_folder, shell` |
| `device` | `device, person or subject, key` |
| `opening` | `side, target, direction, purpose`; publications also the fields of [net.md](net.md) 4.3, with `target: address` the address and `target_check`; programs `name, client, holder, rights[], from_networks[]`, commands those of [security.md](security.md) 4.1 |
| `package` | `package, versions, rights[]` |
| `test` | `targets[], from` |
| `close` | `closes` (number), for a server also `dead`: `true` if a person says that it is off for good, else it left in order; or `delete {volumes[], repositories[]}` |

## 5. Approval and once-proof

**Approval** of one or several orders: `{format: approval/v1, fleet, orders[] {request, plan}}`, sorted by `request`. `request` is the identifier of the order, or the `Idempotency-Key` with which it is submitted, so one approval starts nothing twice.

**Once-proof**, on one or several servers:

`{format: once-proof/v1, fleet, history, orders[] {request, plan}, grants[] {node, request, content, value}}`

| Field | |
| --- | --- |
| `content` | `D("once-content", operation)`: the operation with its whole input, as this server will do it |
| `value` | 32 random bytes this server gave for this content |
| order of `grants` | by `node`, `request`, `content`; each combination stands there once |

1. The control plane asks every server for its value. A server remembers `{content, value, until}` for 5 minutes.
2. The person signs `D("once-proof", …)` once. Because every order and its plan are named, this is also the approval. If the order also needs a ledger entry, the same touch signs it: 3.2.
3. Each server gets the whole proof at once. It finds its own grants, computes each `content` itself from the operation it was told, checks signature and time, and **redeems**: it stores `{request, content, once}` durably and forgets the value.
4. The step may run later. Its start uses the stored permission up. A permission ends with its order, at the latest after 90 days.

A server sees of the others only identifiers and digests. Silent servers: [ledger.md](ledger.md) 4.

## 6. Plan, order, receipt

| Object | Covered by the digest | Left out |
| --- | --- | --- |
| Plan, `plan/v1` | `fleet, changes[], steps[], back[], premises[], effects[], risk, way_back, ledger[], once[]` | `lines`, `duration_s`, `locks`, `claims`, `tightens`: texts, estimates, and what the effects say already |
| `NodeOrder`, `node-order/v1` | all fields of the type | – |
| Receipt, `receipt/v1` | all fields of the type | – |

`plan_digest` = `D("plan", plan)`. `steps[]` and `back[]` are covered with all their fields, also limits and patience, and a ledger draft with the sentence a person reads. `steps[]` stand in the order of the flow, `premises[]` sorted by the name of the kind and the identifier, `effects[]` by their canonical form, both by bytes. What the plan leaves out may change without a new question.
`content` of a receipt is the `once-content` digest of what was done. A receipt is evidence for a `StopProof` only through `StopProof::verify` ([contracts.md](contracts.md)).

## 7. Paper code

32 random bytes. Written as Bech32m (BIP 350) with the prefix `opstend`:

- first character after the `1`: `q` whole code, `p` first half, `z` second half; then 52 characters of data, then 6 of checksum
- printed in capitals: `OPSTEND1`, then groups of four; a reader ignores spaces, hyphens and case
- up to four wrong characters are always found. A tool may show where, and never corrects silently
- the **last six** are the checksum; they are what a page may ask for. Who knows them still lacks 226 of 256 bits
- two halves: the first is random, the second is code XOR first half

**Derived keys:** HKDF with SHA-256, salt `opstend:code:v1`, 32 bytes each.

| `info` | Use |
| --- | --- |
| `opstend:code-open:v1` | identity of age type `mlkem768x25519`, written `AGE-SECRET-KEY-PQ-1…`; its recipient `age1pq1…` stands in the ledger as `code.open` |
| `opstend:code-sign:v1` | seed of an ML-DSA-65 key (FIPS 204, 6.1); its public part stands there as `code.sign` |

## 8. Files

Sealed files are age v1, binary, with recipients of the type `mlkem768x25519` only. Seal keys of servers are such identities too. That our library writes and reads this type like the age tool is (unproven). Age does not say who wrote a file, so each holds a signature **inside**.

| File | Plaintext |
| --- | --- |
| `keys/<repository>.age` | `{signed: {format: keys/v1, fleet, repository, source, key, made_at}, signatures}`; `key` (43 characters) is also the restic password |
| `secrets.age` | the same form, `secrets/v1`, with `point` and `values {name: text}` |
| `start/<time>-<number>.age` | a tar archive, below |
| `start/<time>-<number>.json`, in clear | `{signed: {format: start-label/v1, fleet, number, made_at, code_key, size_bytes, digest, tools {architecture: digest}, how}, signatures}`; `how` explains in plain words how to open everything with age and restic |

**Emergency package:** tar (POSIX ustar), only regular files, no path parts, and `manifest.json` first: `{signed: {format: start/v1, fleet, history, number, made_at, files[] {name, size_bytes, digest}}, signatures}`. A file that is not listed, missing, or different stops the reading.

| Name | Content |
| --- | --- |
| `kernel.jsonl` | the snapshot below |
| `ledger.jsonl` | all entries with their bodies, one per line |
| `log-heads.json`, `index.json` | heads of the logs; sources, points and places |
| `core.json` | CAs, core vault, notification accesses |
| `openbao.snapshot`, `openbao.age`, `openbao-proof.json` | snapshot; its unseal key, sealed to the code; the proof `{key_id, snapshot, sealed, at}` over both digests |
| `keys/…`, `disks/…`, flattened to `keys-<repository>.age`, `disks-<node>-<serial>.age` | source keys and disk keys as sealed by their servers |
| `old-codes.age` | earlier code keys, sealed to the present code |

**Reading it without trust in the finder:** label → decrypt with the code → ledger chain, its first entry against the fingerprint on the sheet → node key of the signer from this ledger → manifest → digests of all files.

**`snapshot()`** is `snapshot/v1`: lines of canonical JSON, each ending in a line feed. First `{format, fleet, history, position, made_at}`; then `{kind: object / order / event / ledger / roster / audit_head, data}`, in this order of kinds; last `{end, digest}` with the number of lines before it and SHA-384 over their bytes. It names no database, so every later store can load it. Secrets appear only as references.

## 9. Package

`package/v1` is an OCI artefact: type `application/vnd.opstend.package.v1`, one layer `application/vnd.opstend.package.body.v1+json` with the package as canonical JSON, further layers for texts, icons and pictures. Authors write YAML; the tool converts it and refuses what section 1 forbids.

| Rule | |
| --- | --- |
| Required | `apiVersion: package/v1, kind, id, version, summary, architectures, units[]` with image by digest |
| Groups and meaning | [apps.md](apps.md) 2.2; schema in `contracts/package/v1` |
| Identity | `id` is `publisher/name`, lower case; `version` orders by Semantic Versioning |
| Unknown field | refused, with its line |
| Signature | `D("package", {id, version, digest})`, `digest` being the one of the OCI manifest; added to the registry as a referring artefact, beside Sigstore where used |

## 10. Change of a format

- The number behind the slash rises when an old reader would misunderstand. New optional names do not raise it.
- Every reader of ledger, packages, key files and snapshots understands **all** earlier numbers, for ever. Writers write only the newest one that every reader in the fleet knows.
- Bytes once signed are never written anew; they are kept as they arrived.

## 11. Worked examples

`contracts/formats/v1/` holds `examples.json`, `keys-example.age` and the script that computes both from fixed public seeds: test keys only. Every implementation must reproduce each digest, accept each signature, and refuse each bad case. The code is the bytes 00 to 1f.

| Example | Value |
| --- | --- |
| `{"b":2,"a":1}`, purpose `example` | `sha384:96415ab2017c630598dca2f7c9402817806fb89e9678b9764b4749f13c5e0e8cfa5bd778ff9c7493500d3779c5e11260` |
| Paper code | `OPSTEND1 QQQQ SYQC YQ5R QWZQ FPG9 SCRG WPUG PZYS NZS2 3V9C CRYD PK8Q ARC0 SMJV XUH` |
| `code-open` | `fffff5d90ff6c6c083b88e54998824a489cde840720dd6c32bdf9b55ea69af10` |
| `code-sign` | `b2599fa042050fd2593dba5dcd9e62055d40932e19dbaaceb56371753410b0a7` |
| Plan of the flow `start` | `sha384:1fffa5aa495d21f941d9cfbbfc3b961bec59c7f66406ccf4cb9a15b0665efadda8883b74a11a946f5ae00357321c75ce` |
| First ledger entry | `sha384:00a97edeb1eb24b7cc563539af5d512e6af30da9a405f9385e6fb10485358b166f1e769f58e16cf349c01705701c1a0f` |
| Once-proof for two servers | `sha384:02da31ddc81eb1e784cefc5dbd18277210986737c5ea04227f24ef2e7ee5d79207b93b68567bedd1e37ed211b8f0744a` |
| One touch: entry 5, `close` of a server | `sha384:fe70f296235d7d9fe983760c705dae97b5e9bedf3687f9b2c2cb0555fd29135e88960c085e6ebb9a8ce3b598cbcd1e7e` |
| its once-proof for two servers | `sha384:88197e8528fa205bec578f17647277a84d9792ebfe8e7a3891cc364191be15e448e1ab80cfb2bd22b4ba1e86fc7ee8a7` |
| what is signed, `joint` | `sha384:70eb2124a07701f02b474fd5922098f8af60b3186deca330866dac2e1162e6752f003a1eef499ffd7521cf9a4cd67921` |

Also there: three passkeys, one per algorithm; a chain of four entries and a fork; command line and code signatures; plan, approval, order, receipt, manifest, snapshot. Bad cases: wrong origin, `rp_id`, type, challenge, algorithm; person not verified; embedded page; name twice; fraction; every single wrong character of the code; a joint signature with the once-proof or the entry of another confirmation, used as an `approval`, with `joint` changed or removed.

## 12. Invariants

| No. | Invariant |
| --- | --- |
| FMT-1 | Two implementations compute the same digest for every example |
| FMT-2 (security) | A signature for one purpose is refused for every other; a joint one fits only the entry and the once-proof it names |
| FMT-3 (security) | A passkey signature is accepted only with its exact `authenticator_data` and `client_data_json`, for the full signing name, and with the person verified |
| FMT-4 | A server that holds no body still detects a changed, missing or moved entry |
| FMT-5 (security) | A once-proof is redeemed at most once per server and content, and only within 5 minutes after its value was given |
| FMT-6 | Files of every earlier number open in every later version |
| FMT-7 (security) | No sealed file is used before the signature inside was checked against the ledger |
| FMT-8 | The code, age and restic are enough to read a source, without our programs |

Tests: FMT-1 to FMT-3 on level 2 and 4, FMT-4 on 2, FMT-5 on 6 and 10, FMT-6 on 4, FMT-7 on 10, FMT-8 on 5 and 8. All arrives in N1, except what belongs to the cluster (N2) and passkeys (N5), whose bytes are fixed here from the start.
