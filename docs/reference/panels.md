# Panels: pages a service brings into OpsTend

A **panel** lets an application OpsTend runs bring its own pages into the OpsTend web app:
facts, tables, forms, buttons and a link to its own interface. OpsTend renders them in its
own look and in the reader's language. The service writes no web code: it describes its
pages in its adapter and answers a few commands with JSON. Every change made on these
pages is a [job](../operations.md) with a preview, a person's approval and the audit trail,
like every other change in OpsTend.

This page is the standard ("panel v1.1", see [what is new](#version-11)) for people who build services for OpsTend. The
machine-readable schema of the `panel:` section is [panel.schema.json](panel.schema.json)
(JSON Schema 2020-12).

## How it works

- The adapter's `actions:` are commands in the service's container. A panel uses two
  kinds: **read actions** (`read: true`) give the data a page shows; **changing actions**
  are the buttons and forms.
- A read action runs when somebody opens the page, also for viewers, without a job.
- A changing action becomes a job `panel.action`. With `preview: true` OpsTend first asks
  the service what it would do and shows that sentence in the preview. A person with the
  action's `role` approves it; then it runs once and its result is kept with the job.
- Each command runs in a one-off container beside the service, with its image, data,
  settings and network, exactly like the adapter's other commands. Nothing listens on a
  port for the panel, and the web app never talks to the service.

## The actions

```yaml
actions:
  - id: people-list          # lowercase letters, digits and dashes
    label: People
    service: glue            # the container whose image runs the command
    command: [glue, people-list]
    read: true               # only reads: runs directly for viewers
  - id: person-add
    label: Add a person
    service: glue
    command: [glue, person-add]
    role: operator           # operator (default) or admin: who prepares and approves it
    preview: true            # OpsTend asks for the effect first (OPSTEND_PREVIEW=1)
    secret: [password]       # result keys shown once, never stored or logged
    input:                   # JSON Schema (2020-12) of an object: the input on stdin
      type: object
      properties:
        uid: {type: string, title: User name, pattern: "^[a-z][a-z0-9-]{0,31}$"}
        name: {type: string, title: Full name}
      required: [uid]
```

| Field | Meaning |
| --- | --- |
| `read` | `true`: the action only reads. It may be a section's `source` and runs for viewers without a job. It may not have `secret`. |
| `input` | A JSON Schema (2020-12) of an object, at most 16 KB. OpsTend checks the input against it before anything runs and sends it as JSON on stdin (`{}` without input). |
| `role` | `operator` (default) or `admin`: who may prepare and approve the changing action. Never lower than OpsTend's own rule for changing an application. |
| `preview` | `true`: before the job is shown, the command runs with the environment variable `OPSTEND_PREVIEW=1` and must only say what it would do. |
| `secret` | Keys of the result's object that are shown once to the person who prepared or approved the job, then deleted. They never reach the job, the audit trail or a log. |

An action that uses any of these fields belongs to the panel: it is not listed among the
application's commands and cannot be run from there.

## What a command prints

Every command prints exactly one JSON document on stdout, at most 1 MiB, within 60
seconds:

```json
{"format": 1, "data": {"users": 12, "ok": true}}
```

| Case | Envelope |
| --- | --- |
| Success | `{"format": 1, "data": <any JSON>}` |
| Preview (`OPSTEND_PREVIEW=1`) | `{"format": 1, "effect": "<one sentence, English>"}` |
| Failure | `{"format": 1, "error": "<text for a person>"}` |

An exit code other than 0 is a failure as well. Anything else (not JSON, another format,
too large, too slow) is shown as "The service did not answer as agreed." in that section
only; the rest of the page still works. The text of `error` is shown to the person as it
is, so write it for them: what went wrong and what to do.

Read actions must never print secrets: their data goes to every viewer.

## The panel

```yaml
panel:
  texts:                         # translations: English text -> text
    de: {"People": "Personen", "User name": "Benutzername", "Lock": "Sperren"}
  pages:
    - id: people
      title: People
      sections:
        - type: facts            # source: a read action returning an object
          title: State
          source: status
          items: [{key: users, label: People, format: number}, {key: ok, label: Answers, format: bool}]
        - type: table            # source: a read action returning a list of objects
          title: People
          source: people-list
          key: uid               # what tells the rows apart
          columns: [{key: uid, label: User name}, {key: locked, label: Locked, format: bool}]
          row_actions: [{action: person-lock, label: Lock, args: {uid: uid}}]
        - type: form             # fields from submit's input schema, filled from source
          title: Settings
          source: settings-get
          submit: settings-set
        - type: actions          # buttons; each asks for its action's input first
          actions: [{action: person-add, label: Add person}]
        - type: link             # the service's own interface, through its publication
          label: Open the full interface
          service: web
          port: 443
```

Each page is a tab on the application's page; an application that fills a slot also lists
its pages under its slot in **System services**.

| Section | What it shows |
| --- | --- |
| `facts` | Values with labels from the object of `source`. |
| `table` | One row per object of the list of `source`. `row_actions` are buttons on each row; `args` fills input fields of the action from columns of the row (field: column). If the action needs more than the row gives, OpsTend asks for the rest. |
| `form` | A form from the input schema of `submit`, filled from the object of `source` (optional). Saving prepares a job. |
| `actions` | Buttons for changing actions. |
| `link` | A link to the service's own interface, only through a [publication](../publishing.md) of this application on that `service` and `port`. Without one the section says so. OpsTend never follows an address a service names. |

Sections appear from the top down, in the order written here. OpsTend asks for the data of
all of them at once, but shows a section only when those above it have their data or a
message why not, so that nothing a person is about to press moves (as on every page of
OpsTend). A slow `source` therefore
holds back what stands below it: put the fast ones first. After 10 seconds without answers
it holds nothing back any more: it goes on saying that it is loading, and the rest appears.

### Version 1.1

Two additions, both optional. A panel that uses neither is a 1.0 panel and nothing changes
for it.

**A section may name itself** with `id` (lowercase letters, digits and dashes). OpsTend
gives every part of a page an address, `panel/<page>/<section>/<row>`, used in links and
by Zorec. Without an `id` the section's place on the page counts (`1`, `2`, …), so give one
to a section that may move. An `id` is used once on a page.

**A table may be drawn** with `draw`. The drawing stands above the table and says the same;
the table stays for looking things up.

```yaml
- type: table
  id: history
  title: History
  source: history-list       # for a timeline: the newest first
  key: id
  columns: [{key: when, label: When, format: datetime}, {key: what, label: What}, {key: who, label: Who}]
  draw: timeline             # or `flow`: stations in the order of the list
  name: what                 # the column that names each station
  when: when                 # timeline only: the column with the time
  by: who                    # timeline: `person` marks what a person did; flow: the words on the arrow
  note: who                  # optional: a few words beside the name
```

`name`, `note`, `by` and `when` name columns of the table (or its `key`). A drawing shows
the first 30 rows; the table has all of them.

**Which OpsTend reads it.** A file that uses `id` or `draw` needs OpsTend 1.121.0 or newer:
earlier versions read adapter files strictly and refuse keys they do not know.
`opstend panel check` says so. In a fleet, such an adapter is not stored while a node of an
earlier version is in it; update that node first.

**Formats** of `items` and `columns`: `text` (default), `bool` (yes/no), `number`,
`datetime` (an ISO 8601 text), `bytes` (a number of bytes), `list` (a list of strings).
Nothing else renders.

**Forms** show text, numbers, yes/no, choices (`enum`) and lists of text. Other fields are
shown as text that cannot be changed. A string with `format: password` or `writeOnly: true`
is a password field.

**Texts** are plain text. Write them in English; give translations under `texts` by
language (`de`, `fr`, `it`, `es`), keyed by the English text. A text without translation
is shown in English; a language OpsTend does not have is ignored. Titles and descriptions
of the input schemas are translated the same way.

## Checks

OpsTend refuses an adapter whose panel names an unknown action, uses a changing action as
a `source` or a read action as a button, takes a row action's input from a column the
table does not have, has a form whose `submit` takes no input, or links to a port the
service does not have. Check your adapter in your own CI:

```sh
pip install "opstend @ git+https://github.com/grethel-labs/opstend@main"
opstend panel check integration/opstend/adapter.yaml   # exit 0: valid; 1: one line per problem
```

## Limits

- Only applications OpsTend runs can bring a panel.
- A panel never changes OpsTend itself and never skips approval; it can only run the
  commands of its own adapter.
- Read actions start a short-lived container each time a page is opened. Keep them fast
  (well under 60 seconds) and their output small.
