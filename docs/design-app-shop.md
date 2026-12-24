# Design: the applications page as a shop

Status: draft, waiting for the owner's approval.

Mock-ups: <https://claude.ai/artifact/PRPY6wCYzZajdPgq5CWfw6> (variant A is the chosen one).
Related: [autonomous updates](design-autonomous-updates.md), and the design "approved
services follow their new releases" (pull request 411, `docs/design-follow-versions.md`).

## Why

The owner, 2026-12-19: the application shop is "viel zu unübersichtlich und umständlich".
Wanted: a page like the catalogs of OpenShift and Docker Hub, dynamic, with updates shown
on the tiles, **one tile per program**, variants of the same application chosen in a step
of the installation, installed and not installed clearly apart, and new versions fetched
automatically. The owner chose mock-up A: one page with two sections.

What the page is today (`web/src/pages/Apps.tsx`):

1. **Five tabs** (Installed, Catalog, Compare software, Sandboxes, System services). What
   runs is a table, what can be installed is a grid, and updates are on neither.
2. **One program, seven tiles.** Inference ships seven adapters (gateway and engine, CPU
   and GPU, engines elsewhere). The page folds them into one tile through a list of ids
   written into the page. Any other program with variants would show every variant.
3. **A tile carries up to seven pills and five buttons** (draft, tested, internet,
   devices, installed, version published, version waits, approve, try).
4. **New services from the sources are a second list** under the grid, with other words
   and other buttons, and are looked for when someone presses a button.
5. **The installation has five steps**, three of which most people never change.

## Goals

- **One page, two sections.** *Installed* (applications, system services and sandboxes,
  each marked) and *Not installed yet*. Search, categories and the filters All, Installed,
  Not installed, Updates.
- **One tile per program.** Adapters say which program they are a variant of. The tile is
  the program. The variant is chosen in the first step of the installation, with a line
  saying which hosts it fits.
- **Updates on the tile.** A tile of an installed program shows the state of its update:
  available, being reviewed, scheduled, running, taken back, waits for approval.
- **Dynamic.** The page is built from one answer of the server that already joins
  catalog, found services, installed applications and update states. The page holds no
  list of ids and no rule about a particular program.
- **Fetched by itself.** The catalog sources and the application versions are looked at
  on a schedule. The page says when it last looked and when it looks next. *Look now*
  stays.
- **A page per program** in the manner of Docker Hub: what it is, who publishes it,
  variants, versions with their notes, what it may reach, where it runs, its update rule.
- **A shorter installation:** variant (only when there are several), settings, where and
  how, check. Resources, devices and network are filled in from the adapter and sit under
  *Advanced* in the settings step.
- **Nothing is lost.** Everything the five tabs do stays reachable (see *Where things go*).

## Non-goals

- Ratings, comments, download counts, screenshots, a public marketplace.
- Logos fetched from the internet. Tiles keep a letter mark; an icon field is a later step.
- Changing how adapters are approved, tried or built. This design changes where it shows.
- Changing how updates run. That is [autonomous updates](design-autonomous-updates.md).
- The page of a single installed application (`/apps/{id}`) beyond its head and its
  update card.

## Anti-goals

- A tile that is installed by one click without the facts a person approves today (what it
  may reach, devices, where it runs). The check step stays.
- Grouping by guessing: two adapters become one tile only when both say so and come from
  the same place (see *Programs and variants*).
- A page that needs the internet to render. Everything comes from the node.
- A variant chooser that hides a difference in rights. Each variant says what it needs.

## Constraints

- **Older nodes refuse unknown adapter keys** (`workloads/holdback.py`). The new adapter
  key therefore gets a node feature, and a stored adapter that uses it is held back until
  every node knows it. A published adapter with the key is refused by an OpsTend that does
  not know it, so service repositories add the key only in a release **after** the OpsTend
  release that knows it.
- **Vendored adapters are replaced as a whole**, never edited (`src/opstend/catalog/*.yaml`
  from inference, advisories, quality-guard). Their grouping arrives with their next
  release.
- Roles as today: viewers see, operators install and try, administrators approve.
- Texts in English, German, French, Spanish and Italian. New locale keys are inserted
  mid-file, not at the end.
- The existing endpoints (`/api/catalog`, `/api/catalog/published`, `/api/workloads`) stay
  as they are: the MCP server, the CLI and Zorec use them.
- Zorec's page guidance names parts of the page by their element ids
  (`src/opstend/zorec/page_targets.json`). A part that moves keeps its id.

## Approaches considered

1. **Group in the page** by repository or by name prefix. No schema change, but it is the
   hard-coded list again in another form, and it cannot name a variant.
2. **A grouping file in OpsTend** that maps adapter ids to programs. Works for built-in
   adapters only. A found or self-written adapter could never join or form a program.
3. **Adapters declare their program, and the server joins everything into one answer.**
   Chosen. It is dynamic for built-in, found and self-written adapters alike, and the page
   becomes a plain rendering of the answer.

For the layout the owner compared two mock-ups and chose A (one page, two sections) over
B (two tabs with an update list on top).

## The design

### Programs and variants

An adapter may carry a `program` block (see *Interfaces*). Adapters with the same
`program.id` are variants of one program when they come from the same place: all built
in, or all with the same `origin` repository. An adapter without the block is a program of
its own with one variant. An adapter that names a program of another place is shown as a
program of its own, with the id `<program.id>@<adapter id>`, and its `problems` say why.

A variant marked `part: true` is a component for people who spread a program over hosts
(the engine without a gateway). It is offered in the chooser under *Only a part*, never
as the recommended variant.

The chooser recommends the first variant, in the adapters' `order`, that fits at least one
host by the existing placement check (`/api/workloads/preview` candidates). It says for
each variant which hosts it fits, and why not for the others.

### The overview answer

`GET /api/apps/overview` joins, on the server:

- the catalog (`rt.adapters()`), grouped into programs;
- found services (`published`), each attached to its program or shown as a new program
  with the mark *new*;
- waiting versions (`pending`) and follow states;
- installed applications and sandboxes with host, state and role;
- for each installed application the state of its update (from `AppUpdates`, the adapter
  offer, open jobs and, when present, the update review of
  [autonomous updates](design-autonomous-updates.md)).

The page asks for it once, and again on the live events it already listens to
(`job`, `workload`, `adapter_build`).

### Looking by itself

The catalog look (`published.look_and_keep`) and the version look of applications get one
schedule setting: every 6 hours by default (1 to 24 hours, or by hand only). The answer
carries `checked_at` and `next_check_at`. A node without internet says so in `problems`
instead of failing.

### The page

- **Head:** title, *Add your own software*.
- **Bar:** search, the four filters with counts, category chips (only categories that
  occur).
- **Status line:** when it looked, when it looks next, number of sources, *Look now*,
  *Manage sources* (the source settings of today, on a page of their own).
- **Update setting:** the fleet-wide default of the update rule.
- **Installed:** tiles with state, version, host, variant, and the update band. System
  services carry the mark *System service* and a different colour of the letter mark.
  Sandboxes carry *Sandbox until 14:20* and the button *Take into operation* when their
  checks passed.
- **Not installed yet:** tiles with category, publisher, newest version, at most one mark
  (*new*, *draft: sandbox only*, *tested: waits for approval*) and one button (*Install*
  or *Try it*). The last tile is *Not there? Add any software*.
- A tile never shows more than one state, one mark and two buttons. Everything else is on
  the program's page.

### The program's page

`/apps/program/{id}`: head with name, publisher, signature state and buttons; the update
card of each installed instance; overview; variants; versions with release notes (the
component of today); *What it may reach* (network, ports, devices, data, resources) for
the chosen variant; where it is installed; administrator actions that were on the tile
(approve, approve a waiting version, try a waiting version in a sandbox).

### Installation

`/apps/install/{program}`: step *Variant* (skipped with one variant; `?variant=` selects),
*Settings* (name, short name, the adapter's settings, and *Advanced* with resources,
devices, network and paths, filled in from the adapter), *Where and how*, *Check*. The
request to `POST /api/workloads` is unchanged. `/apps/install/{adapter_id}` keeps working
and opens the program with that variant chosen.

### Where things go

| Today | Then |
| --- | --- |
| Tab *Installed* (table) | section *Installed* (tiles) |
| Tab *Catalog* | section *Not installed yet* |
| *New services from your sources* | tiles marked *new*; details on the program's page |
| Source settings | *Manage sources* (`/apps/sources`) |
| Tab *Sandboxes* | tiles marked *Sandbox* in *Installed*; filter chip *Sandboxes* |
| Tab *System services* (slots, vulnerability data) | `/apps/system`, linked from the chip *System services* |
| Tab *Compare software* | `/apps/add?tab=compare` |
| *Add any software*, *Write the adapter yourself*, adapter builds | `/apps/add` |
| Core services table | on `/apps/system` |

Old addresses (`/apps?tab=…`) lead to the new places.

## Interfaces (contract)

### Adapter key `program`

```yaml
program:
  id: inference            # ^[a-z0-9][a-z0-9-]{0,39}$; default: the adapter's id
  name: AI gateway         # the tile's name; default: the adapter's name
  description: One API for local models, subscriptions and cloud providers.  # default: the adapter's
  variant: GPU (Vulkan)    # label in the chooser, 1 to 40 characters; required when the block is given
  summary: Local models run on the graphics card.   # one line, at most 160 characters
  order: 10                # smaller first; default 100
  part: false              # true: a component, offered under "Only a part"
```

- Node feature: `adapter-programs`. A stored adapter with the block is held back until
  every node has the feature.
- `name` and `description` of a program are taken from its variant with the smallest
  `order`.
- Rules of `draft.check`: the pattern and lengths above; unknown keys in the block are
  refused.

### `GET /api/apps/overview` (viewer)

```
{ checked_at, next_check_at, looking: bool, interval_hours: int|null, sources: int,
  problems: [{text}], update_default: "autonomous"|"automatic"|"ask"|"off",
  programs: [Program] }

Program  { id, name, description, category, publisher: str|null, origin: "builtin"|"source"|"own",
           repository: str|null, version, status: "curated"|"approved"|"tested"|"draft",
           mark: null|"new"|"draft"|"tested", system: bool,
           variants: [Variant], instances: [Instance], waiting: null|{version, status, reasons:[{text}],
                    items: [{adapter, version, status, key: str|null, reasons:[{text}]}]},
           problems: [{text}],
           found: null|{key, release, file_url, signature: "verified"|"unsigned"|"failed"|"not_checked",
                        problems: [{text}]} }
Variant  { adapter, label, summary, order, part: bool, version, status,
           devices: [str], provides: [str], egress: "none"|"allowlist"|"internet", resources: {cpus, memory_mb, storage_gb} }
Instance { workload, name, variant: adapter id|null, version, host_name: str|null,
           environment: "production"|"sandbox", state, role: "app"|"system", expires_at: str|null,
           checks_passed: bool|null, policy: "autonomous"|"automatic"|"ask"|"off", update: null|Update,
           job: null|{id, state, title} }
Update   { state: "available"|"reviewing"|"scheduled"|"running"|"taken_back"|"waits"|"failed",
           version, kind: "rebuild"|"patch"|"minor"|"major"|"adapter", text,
           step: int|null, steps: int|null, scheduled_for: str|null, job: str|null, review: str|null,
           reasons: [{text, kind?}] }
```

`Program.id` matches `^[a-z0-9][a-z0-9-]{0,39}(@[a-z0-9][a-z0-9-]{0,39})?$`: the `@` form
is an adapter that names a program of another place and stands alone (the adapter key
`program.id` itself never has an `@`). `problems` is always a list, empty when nothing
is to be said, and says why such a program stands alone.

A service a source offers that is not taken into the catalog yet is a `Program` with
`mark: "new"`, `variants: []` and `found` set: `key` for `POST /api/catalog/published/take`,
the release and the file, `signature` the worst over its images, and its `problems` (with
problems the page offers no taking). For every other program `found` is `null`.

`Variant.provides` names the slots its adapter provides, as `GET /api/catalog/{id}` shows
them (for example `public-entry`); `[]` for none.

`waiting` is a higher version beside the program's: `status` `draft` or `tested` (a
version that waits for its sandbox and approval), `waits` (a followed entry that waits
for an administrator) or `found` (a source offers it and nobody took it yet).
`waiting` shows the most urgent one; `items` lists every waiting version of the
program, one per adapter. `key` names the followed entry (from following) or the found
release; it is `null` for a version that waits in the adapter's own pending slot.

`update` is `null` when the instance runs the newest version it may get. `text` is one
sentence in the reader's language. With several open updates of one instance the most
urgent is shown: running, failed, taken back, waits, reviewing, scheduled, available.
`job` is the instance's job as the job engine names its states (`awaiting_approval`,
`scheduled`, `running`, `verifying`, `rejected`, `failed`, `rolled_back`, `cancelled`):
the newest one that has not ended; else, while the instance does not run, the newest that
ended without success. A job that succeeded is not shown (`null`): the instance's own
state says what it did. Not the same as `update` (the update band) or `Program.waiting`
(versions); both stay as they are.

`reasons` says more than the title, in the same form as `Program.waiting.reasons`: for an
update review that waits (also one a person held), was taken back or failed, its reasons
with their `kind` (`reviews.model.ReasonKind`); for a failed update job one reason, the
error of its failed step, without `kind`. Empty means nothing beyond the title.

### Other endpoints

| Endpoint | Meaning |
| --- | --- |
| `GET /api/apps/programs/{id}` (viewer) | one `Program`, with each variant's whole adapter (as `/api/catalog/{id}` gives it) under `variants[].definition`. `404` unknown program |
| `GET /api/apps/programs/{id}/fit` (operator) | `{variants: [{adapter, fits: [host names], reasons: [{host, text}]}], recommended: adapter id\|null}` |
| `GET /api/catalog/look`, `PUT /api/catalog/look` (admin) | `{interval_hours: 1..24\|null}`; `422` outside the range |
| `POST /api/catalog/published/look` | unchanged; also starts the version look of applications |

Routes of the web app: `/apps`, `/apps/program/{id}`, `/apps/install/{program}?variant=`,
`/apps/add`, `/apps/sources`, `/apps/system`. Test marks: `data-testid="program-tile"`
with `data-program`, `data-testid="update-band"` with `data-state`.

### Order

1. OpsTend releases the adapter key `program`, the node feature and `draft.check`'s rules
   (a small release of its own; the page does not change yet).
2. inference releases its adapters with the block (seven adapters, program `inference`).
3. OpsTend vendors that release and, in the same release, switches to the new page and
   removes the hard-coded list. The endpoints and the page are built against this
   contract while 1 and 2 run.

## Decided by the owner

- 2026-12-19: one tile per program, variants chosen while installing; updates on the
  tiles; installed and not installed apart; versions fetched by themselves; layout A.

## My calls (correct me)

- System services and sandboxes are tiles in *Installed* with a mark, not sections of
  their own.
- Grouping needs the same place of origin, so that a foreign adapter cannot slip into a
  trusted tile.
- A new endpoint for the page; the existing ones stay untouched.
- Looking every 6 hours by default.
- No logos yet.
- Four steps instead of five, with *Advanced* folded into the settings step.
- The new page goes out only together with inference's `program` blocks, so that there
  is never a release with seven Inference tiles.

## Left to the builder

- Exact styling within `web/src/styles.css` and the mock-up, in both colour schemes and
  at phone width.
- Whether `overview` is computed on each request or kept and refreshed on events.
- The texts of `Update.text`, within the words the update pages use today.
