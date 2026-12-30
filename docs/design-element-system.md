# Design: one element system for every page, readable and operable by Zorec

Status: built. Approved by the owner on 2026-12-22; every page is made of elements and the
move of [section 11](#11-the-move-step-by-step) is closed. The decisions are in
[section 13](#13-decided-2026-12-22). The numbers in
[Speed](#7-speed) come from a small spike; those of the app are printed by
`elements.perf.spec.ts`.

Where the build differs from this design:

- Section 2 and 8 describe the older search by `data-zorec` as it was; it is gone.
- `data-zorec-private` stays: it marks what only a person sees (typed text counts as
  secret, Zorec closes his eyes).
- The server's own guidance names elements by the ids in `src/opstend/zorec/page_targets.json`.

Goes together with the new look of the web app (designed separately): both replace the
same base components, so they should be built once.

## 1. Why

The owner asked for this on 2026-12-22, in short:

- Every element of every page and sub-page, also on the pages of services, inherits from
  one element that **Zorec and code can read and mark** (several kinds and colours:
  important here, edited, missing, …).
- Every element that does something derives from **a child of that element** which makes
  it clean for Zorec to operate.
- The top element of each page gives a **recursive index of all its sub-elements**, for
  finding one's way through programs.
- All of it **very fast**, the app very intuitive, the basic functions working together.
- **Settings**: simple, uniform, one abstracted system, and Zorec can operate them
  completely.
- The code stays **clean, readable by people and modular** by today's standards.

## 2. How it is today

Read from `web/src` at commit `3a94afb8`:

| What | Today |
|---|---|
| Base components | `components/ui.tsx` has `Card`, `Pill`, `Meter`, `Dialog`, `Tabs` and a few more. There is no button, field, switch or row component. |
| Controls in pages | 100 `.tsx` files write their controls directly: 439 `<button>`, 294 `<input>`, 79 `<select>`, 21 `<textarea>`, 152 `<a>`, 31 `<table>`. Size, label and state are decided at each place. |
| What Zorec sees | `pageContext()` in `components/Zorec.tsx` searches the page on every question: the first 40 nodes with a `data-zorec` attribute (68 such places in 30 files) and the first 30 form fields with a `name`. A label is guessed from `aria-label`, the nearest `<label>` or the text. |
| What Zorec can do on a page | Four commands from the server (`zorec/assistant.py`, `UI_KINDS`): `navigate`, `highlight`, `fill`, `diagram`. `fill` types into the DOM node through the browser's value setter; `highlight` draws one ring for five seconds. It cannot press a button, switch a tab, open a row or say "this is missing". |
| Protection | `data-zorec-private` and `data-zorec-manual` keep Zorec from filling a field; password fields are never filled and their values are not sent. |
| What reaches the language model | Of every other named field the first 60 characters of its value, whatever was typed there, plus the labels of the 40 marked nodes. A field is kept back only if its author thought of the attribute. |
| Pages of services | Panel v1 (`docs/reference/panels.md`): a service describes pages in its adapter (facts, table, form, actions, link); OpsTend draws them with one renderer (`components/Panel.tsx`). The service ships no web code. |
| Settings | Applications: typed items from the server (`web/src/config`, design in `design-app-config.md`). OpsTend's own settings: 13 tabs, each a hand-written form. |

What follows from it:

- There is nothing to inherit from. The same button exists 439 times.
- Zorec's view is a guess, cut off at 40 and 30, and blind to anything without the
  attribute. Nothing tells it what a control does.
- Pages of services are already drawn by OpsTend's own code. Whatever the one renderer
  uses, every service gets, without a change in any service.
- The search itself is not slow (about 1 ms for 5,000 nodes in the spike). The gain of
  a register is that names, kinds, states and actions are **declared instead of
  guessed**; speed is kept, not won.

## 3. Goals and non-goals

Goals:

1. One contract, `Element`, that every visible part of a page fulfils: stable id, kind,
   name, state.
2. One contract derived from it, `Control`, for everything that does something: named
   actions with typed parameters.
3. Marks: several kinds, set by Zorec or by code, visible without relying on colour.
4. `page.index()`: all elements of the page as a tree, without searching the DOM.
5. The budgets in [Speed](#7-speed), held by a test.
6. Changing actions still become jobs with preview and approval. Zorec never changes
   anything by pressing a button unseen.
7. Every setting of OpsTend and of every application is an element of the same kind, and
   Zorec can list and set all of them.
8. No page loses a function on the way.

Non-goals:

- A general component library for other projects.
- Web code shipped by services. The panel standard stays declarative.
- Replacing excaliplant: it stays the renderer of the topology and of Zorec's drawings.

## 4. The model

```ts
/** What every part of a page is. */
interface ElementSpec {
  id: string;            // stable, unique on the page: "config/username"
  kind: ElementKind;     // "page" | "section" | "fact" | "list" | "row" | "text" | …
  name: string;          // what a person calls it, in the reader's language
  state?: ElementState;  // "ok" | "warning" | "problem" | "busy" | "off" | "empty"
  value?: string;        // what it shows, as text; never for a secret
  share?: "value" | "filled" | "none";  // what of the value may reach the language model (section 8)
}

/** What every part that does something is. */
interface ControlSpec extends ElementSpec {
  kind: ControlKind;     // "button" | "field" | "switch" | "choice" | "tab" | "link" | "setting"
  actions: ActionSpec[];
  disabled?: string;     // why it cannot be used right now, as a sentence
}

interface ActionSpec {
  name: string;                       // "press" | "set" | "open" | "select" | a named one: "restart"
  effect: "look" | "draft" | "change"; // see below
  by?: "person";                      // only a person may do it; Zorec never, not even as a preview
  input?: Schema;                     // the same JSON Schema subset the panel standard uses
  run: (input?: unknown) => Promise<ActionResult>;
}
```

**Switched off.** A button or a box that says why it is `disabled` stays within reach of
keyboard, finger and screen reader (`aria-disabled`). Whatever presses it, a script too,
does nothing but show the reason beside it for a moment; one place keeps it from acting
(`elements/why.ts`). While a button works on what was asked, it is `busy` and off for the
browser as well.

Three effects, and only three:

- **look** changes what is shown: open a tab, unfold a row, scroll to something.
  Zorec may do it freely.
- **draft** changes what is typed but not saved: fill a field, flip a switch on a form.
  Zorec may do it; the element is marked *edited*, and nothing has happened yet.
- **change** changes the fleet or OpsTend. `run` never executes it when Zorec calls: it
  returns a job in preview, or, for the few changes that are no job today, it opens the
  confirmation and stops there (see "Changes that are no job" below). A person approves
  or presses, as today.

**Only a person** (`by: "person"`). Some actions Zorec must never trigger, not even as a
preview:

- approve or reject a job or a rollout,
- type or reveal the value of a secret,
- sign in, sign out, set a password, set up or confirm the second factor,
- give or take roles, create or remove users and tokens,
- unseal the secret store, replace the data key, switch to emergency mode.

`page.invoke` refuses them with one sentence ("Only you can approve a job."). Zorec may
mark the element (*important*, "your turn here") and nothing more. This puts the rule
"nobody approves their own proposals" into the contract instead of into each page. The
list is in one file (`elements/person-only.ts`), matched by action name and by API path.

**Honest labels.** Nothing in a type stops an author from calling a button *draft* while
it sends a change. So it is tested on the demo server: a test walks every page of
`e2e/pages.ts`, invokes every *look* and *draft* action of the index and fails if any
request other than `GET` or a call of the group *reads* (below) leaves the browser (Zorec's
own endpoints excepted). A second
test checks that no action whose API path is in the person-only list lacks
`by: "person"`.

**Changes that are no job.** The web app has about 170 distinct changing calls (`POST`,
`PUT`, `DELETE` in `web/src`). Most prepare a job. Some change something at once; read
from the call sites, not yet checked one by one against the server:

| Group | Examples | Decided |
|---|---|---|
| Person-only | `jobs/…/approve`, `jobs/…/reject`, `secrets/…/values`, `…/reveal`, `session`, `account/second-factor`, `users`, `tokens`, `secrets/unseal`, `data-key/replace`, `emergency/switch`, `zorec/share-typed` | `by: "person"` |
| Changes the fleet or OpsTend's settings directly | several `PUT`s of settings and policies (`policy`, `notifications`, `storage/rules`, `workloads/…/update-policy` and others) | become jobs, as section 9 says for settings |
| Throws a proposal away | `workloads/…/discard`, `relocate/decline`, `publications/…/withdraw`, remove a draft from the catalog | stay direct, `effect: "change"`: `invoke` opens the confirmation and stops, a person presses |
| Only reads (`reads`) | `workloads/preview`, `publications/preflight`, `network/explain` | creates no job and no audit entry, changes no setting and nothing on a host; may refresh OpsTend's own picture of its hosts and look up and check a public name. Needs no person and no confirmation; `look` and `draft` may send `GET` and these, never an `ask` call. No path enters without a server test that holds these limits |
| Asks or tests, changes nothing lasting | `updates/check`, `security/scan`, `notifications/test`, `push/test`, `storage/locations/…/check` | stay direct, `effect: "change"` with its `call` (the list is `web/src/elements/asking.ts`): a person's press sends at once; `invoke` opens one confirmation that says what is asked and where (`asks`), and stops. A page that changes, or an element that goes, takes the question with it |
| Concerns only this person's view | `session/lang`, `first-steps`, `push/subscriptions` | stay direct, `effect: "change"` with confirmation |

Step 1 of the move writes the full list from the code as a test fixture, so every
changing call is in exactly one group and a new one fails CI until it is sorted.

"Inherits from" in React terms: components are not classes, so the inheritance is in the
types (`ControlSpec extends ElementSpec`) and in **one hook that everything goes
through**. A lint rule keeps anything from going around it (section 6).

### Ids

- A path of short names, unique among siblings: `config/access/username`.
- Given by the author for fixed parts, taken from the data for repeated ones: a row of
  the jobs list is `jobs/<job id>`, a panel table row `panel/<page>/<section>/<row key>`.
- Never an index in a list, never a translated text. An id does not change with the
  language or the order.
- The page is the root: `/apps/mqtt-broker?tab=config` plus the id names an element
  anywhere in the app. A link can carry it (`#/apps/mqtt-broker?tab=config&el=config/access/username`)
  and the page scrolls there and marks it.

### Marks

| Mark | Means | How the underlay is drawn, besides colour | Badge | Who sets it |
|---|---|---|---|---|
| `important` | look here | solid stroke, filled like a marker | arrow | Zorec, guide |
| `edited` | changed, not saved | solid stroke, no filling | dot | forms, Zorec after a draft |
| `missing` | needed and empty | dashed stroke, no filling | "?" | validation, Zorec |
| `problem` | something is wrong here | double stroke, hatched filling | "!" | validation, health |
| `new` | was not there last time | dotted stroke, no filling | star | updates, guide |
| `done` | handled | thin solid stroke, light filling | check | guide, first steps |

**The shape of a mark** (owner, 2026-12-22): a mark always has the shape of the element
it marks, lies behind it and is a little larger, so an edge of a few pixels shows all
around, like a sheet laid underneath. A box gets a box, a pill a pill, a row a row, a
round thing a circle, a node of the map the outline of that node. Never a general ring
around things. The kind stays readable from stroke, filling and badge, not from colour.

- A mark has a kind, an optional sentence (shown as a tip and read to screen readers)
  and an owner (`zorec`, `form`, `guide`), so one owner can clear its marks without
  touching another's.
- Each kind differs by stroke, filling and badge; colour only repeats it. The sentence is
  attached with `aria-describedby`; a new mark from Zorec is announced once in a live
  region.
- With reduced motion a mark appears without movement.
- How long a mark lives: marks belong to the page view. Zorec's and the guide's marks
  stay while the person is on the page and are gone after leaving it or loading it
  again; they are kept in memory only, never stored. The exception is the link with
  `&el=…`, which marks its element again when opened. `edited` belongs to the form: it
  lives exactly as long as the unsaved value, and leaving a page with unsaved values
  asks first, as today. `problem` and `missing` from validation or health are set again
  from the data whenever the page is drawn.
- How it is drawn without a React render: `page.mark` sets `data-mark` on the element's
  DOM node and puts one underlay node into it as first child, behind the content
  (`z-index: -1` inside the element's own stacking context) and 5 px larger on each
  side. React does not own that node and is not told.
- Where the underlay gets its shape and size:
    - HTML elements: from CSS alone. The underlay is `inset: -5px` and takes the corner
      radius of its element (`border-radius: inherit` plus the 5 px), so box, pill, row
      and circle come out right and follow every change of size without a script.
    - With the hand-drawn look the outline is a drawn path, which needs width, height
      and radius in pixels. They come from **one** shared `ResizeObserver` that watches
      only the elements marked right now; it hands over the sizes without forcing a
      layout. A change of size draws the underlay of that one element again, at most
      once per frame; the strokes keep a fixed seed per element id, so they do not
      jitter.
    - Nodes of the map: a second copy of the node's own outline, widened by a stroke,
      placed before it in the drawing (excaliplant's hook gives the node, section 6).
    - Table rows cannot hold an underlay in every browser; the row's cells carry it
      together (first cell left edge, last cell right edge).
- Budget: marking one element is one attribute and one node (0.5 ms). 500 at once are
  500 small nodes in one frame; with the CSS underlay this stays in the 8 ms of section
  7, with drawn paths it has to be measured again in step 1 (the spike measured
  attribute and badge only). If it does not hold, the drawn underlay is used up to a
  count (say 50 marks) and the CSS one beyond it.

### The index

```ts
interface IndexEntry {
  id: string; parent: string | null; kind: string; name: string;
  state?: string; value?: string; marks: string[]; actions: { name: string; effect: string }[];
  more?: number;   // a list: how many rows are not in the index
}
page.index(): IndexEntry[]            // everything, parents before children
page.index({ under: "config" })       // one branch, from any element that has children
page.tree(): TreeEntry                // the same as a tree: each entry with `children`
page.tree({ under: "config", depth: 2 })
page.ready(): Promise<void>           // resolves when the page has entered its elements
page.find(id) / page.mark(id, kind, why) / page.clear(owner) / page.invoke(id, action, input)
```

- Recursive, literally: every element with children can give its own branch, as a list
  (`index({ under })`) or as a tree (`tree({ under })`), not only the page. `tree` is one
  pass over the flat list; both are cached together.
- `page.ready()`: elements enter batched per frame, so right after `navigate` or after
  opening a tab the index is not complete yet. `ready` resolves when the route has
  drawn, its first data has arrived, one frame passed without anything entering and the
  pen has drawn what is on screen (it starts only once the browser has said what is near,
  which Safari does late after a large first rendering). A pen still at work after the
  3 seconds does not make the page fail to be ready.
  `page.index`, `page.tree` and `page.invoke` from Zorec wait for it (at most 3 s, then
  they answer with "the page is still loading"), so Zorec does not guess.

- The index is read from a register that elements enter when they appear and leave when
  they disappear. No call searches the DOM.
- It is a flat list with parent ids; a tree is one pass over it. Flat is smaller to send
  and faster to cut.
- Long lists: a list is an element that knows its rows from its **data**, not from what
  is drawn. The index holds the first 50 rows and `more`; `page.index({ under: "<list id>", from: 50 })`
  gives the next ones. So 800 guests cost nothing until someone asks.
- A dialog is a branch of the page that opened it; its controls are in the index while
  it is open.

## 5. Three ways to build it

| | A · Register in React, base components | B · Custom elements (web components) | C · Attributes and an observer |
|---|---|---|---|
| How | A hook `useElement(spec)` enters each element in the page's register on mount. A small set of base components (`Button`, `Field`, `Switch`, …) is built only on it. | Classes `OtElement` and `OtControl extends OtElement` as browser custom elements; pages write `<ot-button>`. | Keep writing plain controls; add `data-el-*` attributes; a `MutationObserver` keeps a register. |
| Inheritance | By types and by one hook; enforced by lint. | Literal class inheritance. | None; a convention. |
| Named actions | Functions in the component, typed. | Methods on the class, typed. | Only what the DOM can do (click, type). |
| Parent and child | From React context, exact. | From the DOM tree, exact. | From the DOM tree, guessed across portals and dialogs. |
| Accessibility | Native `<button>`, `<input>`; nothing to rebuild. | Buttons and form fields have to be rebuilt as form-associated custom elements; focus, labels and validation by hand. | Unchanged. |
| Work | Every page moves to the base components (about 1,000 controls). | The same move, plus a second component model beside React. | Little. |
| Fits the request | Yes. | Yes, at the price of accessibility risk and two models. | No: no real actions, no inheritance, an observer over the whole DOM. |

**Decided: A.** It gives the contract the owner asked for with the tools the app
already uses, keeps native controls (and with them the accessibility the tests guard),
and the move to base components has to happen for the new look anyway. B is the only
way to literal inheritance, and it is the wrong trade: the hard part of a button is
its behaviour for keyboard, screen reader and form, which the browser gives for free
only to the native element. C is what exists today with more attributes.

## 6. Modules

```
web/src/elements/
  types.ts        ElementSpec, ControlSpec, ActionSpec, Mark, IndexEntry. No code.
  register.ts     The register of one page: add, remove, find, index. Plain TypeScript,
                  no React, no DOM. Tested in Node.
  marks.ts        Draws marks on DOM nodes and in the badge layer. No React.
  useElement.ts   The one hook: enters the spec, returns the props for the DOM node.
  Page.tsx        The root: owns the register, gives it to the hook by context,
                  exposes page.index() and the others.
  parts/          Section, Fact, List, Row, Text            (ElementSpec)
  controls/       Button, Field, Switch, Choice, Tabs, Link, Setting   (ControlSpec)
  zorec.ts        What Zorec gets: the index as page context, mark, invoke.
  turns.tsx       A page appears from the top down (below, "Nothing moves").
  leave.ts        Holds the address while a page asks before it is left. No React.
  index.ts        What pages may import.
```

Rules that keep it clean:

- `register.ts` and `marks.ts` know nothing of React; `controls/` knows nothing of Zorec;
  pages import only from `elements/index.ts`.
- One file, one thing, under about 150 lines. A control is a native element plus the
  hook; it has no styles of its own beyond its class.
- An `oxlint` rule forbids `<button>`, `<input>`, `<select>`, `<textarea>` and `<a>`
  outside `web/src/elements/`. It fails the build from the first step on; the files that
  have not moved yet are on an exception list, and the list only gets shorter.
- `components/Zorec.tsx` loses `labelOf`, `find`, `pageContext`, `typeInto` and
  `spotlight` (about 120 lines) to `elements/zorec.ts`.

### Nothing moves while a page loads

A page asks for all its data at once but is drawn from the top down: what stands after the
first part that still waits is there, yet not drawn, so that no button moves away from
under a finger. It is out of the keyboard's way, not read out and not in the index, and
`page.ready()` does not answer meanwhile. What was drawn once stays. After 10 seconds,
counted for the page and not for each part, nothing is held back.

`<Loading />` says that it waits. A part that draws nothing, or less, until its data is
there puts `<Waits on={waiting} />` in its place (`waiting` comes from `useData`). A row
whose things move each other carries `data-together`. `e2e/turns.spec.ts` opens every page
of `e2e/pages.ts` with its answers held and fails when anything moves.

### Pages of services

The panel renderer is the first thing that moves. From then on every table, fact, form
field and button of every service is an element with an id, a kind, a name and actions,
and no service changes anything.

For stable ids the panel standard needs one addition (panel v1.1, backwards
compatible): a section may carry an `id`; without one it is derived from its place, as
today. `opstend panel check` reports duplicate ids. Fields, table columns, row keys and
actions already have keys.

The contract across repositories is therefore the panel standard, not shared web code.
A service's own web interface (the one a panel links to) stays outside; see the open
decisions.

### Topology and drawings

excaliplant keeps drawing. The topology enters its nodes in the register from its data
(kind `node`, actions `open`, `select`), so they are in the index like everything else.
Marking a node on the drawing needs a way to style one node from outside. excaliplant
has it since 1.11.0: element hooks (`@hook #id .class`; code in `src/syntax/hooks.mjs`,
described in `docs/hooks.md` of excaliplant, added with commit `2b9c6ed`); OpsTend uses
1.15.0. A mark on a node is therefore a class on its hook, no change in excaliplant.

## 7. Speed

Budgets for a page with **5,000 registered elements**, on a mid-range phone (measured
as desktop Chromium with the CPU slowed four times):

| Operation | Budget (95th percentile) | Spike, CPU ×4 |
|---|---|---|
| `page.index()` after a change | 3 ms | 1.1 ms |
| `page.index()` unchanged (cached) | 0.1 ms | below 0.1 ms |
| Index as JSON for Zorec | 5 ms | 2.4 ms |
| `page.find(id)` | 0.01 ms | below 0.001 ms |
| Mark one element | 0.5 ms | 0.1 ms |
| Mark 500 elements at once | 8 ms (half a frame) | 4.1 ms |
| Entering 5,000 elements on mount | at most 15 % on top of drawing them | 7.7 ms next to 9.3 ms for bare nodes |
| React renders caused by a mark | 0 | not measured |

The spike is a plain `Map` and bare DOM nodes without React; the real numbers will be
higher. It shows the budgets are reachable, not that they are met.

How it is held:

- A test `elements.perf.spec.ts` in the `large` project (the demo with 200 machines and
  800 guests) opens the heaviest pages, slows the CPU four times through the browser's
  debugging protocol, runs each operation 50 times and compares the 95th percentile with
  the budget. Over budget fails CI. What is too short to be timed alone under the slowed
  processor, such as the index after one change, is measured as a group of calls, and in CI
  the `large` project runs on a machine of its own.
- "0 renders" is checked with React's profiler: marking 500 elements commits nothing.
- A unit test fills the register with 5,000 and 50,000 entries in Node and checks that
  the time grows no faster than the count.

How it is kept fast:

- The register is a `Map` by id plus a list of children per parent; the index is cached
  until something enters, leaves or changes.
- Elements enter and leave in an effect, batched per frame.
- A change of name, state or value updates the entry in place; it does not rebuild
  anything.
- Lists enter their rows from data, 50 at a time on demand.
- Marks touch one attribute and one badge; no layout is read while writing.

## 8. Zorec

Built as described here. The tools are called `page_describe`, `page_mark` and
`page_invoke`, because model providers allow no dot in a name. The whole index goes to
the server with the question, which cuts the outline and answers `page_describe` from it.
Zorec learns the elements of a page he opens himself with the next question; until then
the browser checks what he asks for there. What a person typed is also taken out where
the page repeats it, for example in a label. His own window is not part of the outline.

- **Reads**: instead of 40 guessed nodes, the page's outline (sections and lists with
  their counts, all controls with name, state and actions), at most **6,000 characters**
  of JSON (about 1,500 tokens; today's context is, by its limits of 40 and 30, at most about 5,000); details of a
  branch on request through a tool `page.describe(id)`, at most 4,000 characters per
  call. What does not fit is counted (`more`), not dropped silently.
- **What of a value reaches the model** is decided by the element's kind, not by an
  attribute someone has to remember:
    - kind secret or password: never, and no element can switch that on (`share` is
      ignored);
    - closed values (switch, choice, number, tab, state): the value;
    - text a person typed (text fields, text areas, search): only that it is filled and
      how long it is (`share: "filled"`). The author of a field can allow the value
      (`share: "value"`), for example for a host name. Reason: typed text is where
      tokens, addresses and names of people end up, and Zorec mostly needs to know
      *whether* something is filled in, not what. Today the first 60 characters of every
      such field go out; that ends. It is a setting ("share typed values with Zorec",
      off by default, an OpsTend setting like any other and so changed by a job): switched
      on, typed text of fields that are not secret goes out as `share: "value"` does;
    - facts and table cells: the value, after the redaction below.
- **Redaction**: the outline and every `page.describe` answer go through the same
  `redact(text, known)` as console output since #543, with the secret values of the
  applications the page shows as `known`. A panel's fact or table cell that happens to
  show a secret value is replaced before it leaves the server towards the model.
- **Data is not instruction**: names and values that come from data (application names,
  job messages, panel contents, host names) go to the model in a separate block marked
  as page data, with the rule in the system prompt that nothing in it is an order. They
  are never joined into the instructions, and a `page.invoke` is only accepted for an id
  and an action the index really holds.
- **Marks**: a tool `page.mark(id, kind, why)` replaces `highlight`. Several marks at
  once, of different kinds, staying until cleared or until the person leaves the page.
- **Operates**: a tool `page.invoke(id, action, input)`. *look* and *draft* run at once
  and are noted in the chat as today ("Opened …", "Filled in … – check before you
  send"). *change* comes back as a job in preview, or stops at the open confirmation;
  Zorec shows it and waits. An action with `by: "person"` is refused with one sentence,
  and Zorec may mark the element instead.
- `navigate`, `highlight` and `fill` stay as short forms; `highlight` and `fill` take an
  element id. The ids the server's own guidance names are in
  `src/opstend/zorec/page_targets.json`, and a test of the web app finds each on its page.
- What stays true for secrets: Zorec sees that a secret exists, its name and when it was
  changed. It never gets the value, cannot fill it in and cannot reveal it; a person
  types it. This is today's rule (`canFill`), now a property of the `setting` control
  instead of a check in Zorec.

## 9. Settings

One kind of element, `setting`, for every value a person can set, in OpsTend itself and
in every application:

- It has a name, help, a type (text, number, yes/no, choice, list, secret), a value, where
  the value comes from, and whether it is set.
- Actions: `set(value)` is a *draft*. The page has one `apply()`: a *change*, so a job
  with a preview of every changed value and approval.
- The form of an application's settings (`web/src/config`) already works from typed
  items from the server. OpsTend's own 13 settings tabs move to the same items: the
  server describes each setting once (name, type, limits, role), the page is drawn from
  the description.

Complete operation by Zorec does not go through the page:

- The server gives one list of all settings (`GET /api/settings/index`: id, name, type,
  value unless secret, role), for OpsTend and per application.
- A server tool (`prepare_setting`, `POST /api/settings/changes`) prepares the job
  directly. If the page is open, the changed settings are marked *edited* and the preview
  is shown; if not, the job waits under Jobs like any other.
- One value does not wait: when a person switches the kill switch **on** in the web app it
  holds at once, because stopping the automation must not depend on an approval. Switching
  it off is a job, and so is both when Zorec or a program asks. The list says this of the
  setting itself (`at_once`), so no page has a special path.
- A test compares both directions: every setting in the server's list is an element on
  some page, and every `setting` element on a page is in the list. A setting Zorec
  cannot reach fails the test.

## 10. What people get from the same register

Only what follows from the register without building anything special:

- **Go to …**: one search field (and a key) that finds any element of the page by name
  from the index, and any setting of OpsTend or of an application from the settings
  list of section 9. Enter goes there and marks it.
- **Copy a link to this**: every element has an address (`…&el=<id>`); the link opens
  the page, scrolls there and marks the element. Useful in a note, a ticket or a
  message from Zorec.
- **One keyboard**: the base components bring the same keys everywhere (Tab order from
  the tree, arrows inside tabs and lists, Enter and Space, Escape closes the innermost
  layer), instead of whatever each page did.
- **One "changed, not saved"**: every form shows the *edited* mark on what was changed,
  counts the changes in the same bar, and offers the same "Discard" and the same
  question before leaving. Every save band signs its form in (`leave.ts`), so several forms on a
  page make one question (`parts/LeaveQuestion.tsx`) with one count. It asks on a tab, a link,
  back and forward, and leaves reload and close to the browser's own question. What a save put
  into a job asks nothing, until it is changed again or the job does not take it.
- **The same marks for validation**: *missing* and *problem* look and read the same on
  every form and every service panel, with the sentence saying what to do.

## 11. The move, step by step

No step removes a function; every step keeps the existing tests green.

1. **Ground**: `types.ts`, `register.ts`, `marks.ts`, `useElement.ts`, `Page.tsx`, with
   unit tests and the speed test, and the sorted list of all changing calls (section 4).
   Nothing on screen changes.
2. **Base components** in the new look, each with its accessibility test.
3. **Panel renderer** moves: all pages of all services are elements.
4. **Zorec** reads the index and gets `page.mark` and `page.invoke`; the old search stays
   as a fallback for pages not moved yet.
5. **Pages**, one group per pull request, in this order: settings of an application,
   OpsTend's settings (with the settings list on the server), Jobs, Applications,
   Systems and details, Network, Operations, the rest. Each pull request also makes its
   pages fit the phone (the audit of 2026-12-21 lists what is wrong where).
6. **Close**: the exception list of the lint rule is empty and removed, `data-zorec`
   and the fallback are removed, panel v1.1 is documented.

Steps 2 and 5 are the new look. Doing the look first and the elements later would touch
every page twice.

## 12. Tests

- Register: unit tests in Node (enter, leave, change, order, cut lists, 50,000 entries).
- Every base component: axe, keyboard, 44 px, its element entry and its actions.
- Every page in `e2e/pages.ts`: the index has no duplicate id, every control has a name,
  every *change* action returns a job in preview or stops at its confirmation, and
  nothing else.
- Honest labels and person-only: the two tests of section 4.
- What reaches the model: for every page, the outline holds no value of a secret the
  demo knows, no typed text without `share: "value"`, and stays under 6,000 characters.
- `page.ready()`: right after `navigate`, an `invoke` on an element of the new page
  succeeds without a wait in the test.
- Marks: each kind is told apart with colours removed (a screenshot in grey); on a box,
  a pill, a row, a button, a field and a map node the underlay has the element's shape,
  lies behind it and shows 3 to 8 px on every side.
- Settings: the two-way comparison of section 9.
- Speed: section 7.

## 13. Decided (2026-12-22)

The owner approved the design with every recommendation. What holds:

1. **Way A**: a React register and base components. It is not class inheritance; the
   contract is inherited through types and one hook, and lint enforces it.
2. **Marks**: the six kinds of section 4 to start with; a kind is one line to add. A
   mark has the shape of the marked element, lies behind it and is a little larger.
3. **Zorec presses *look* and *draft* actions without asking each time**, as today for
   "open" and "fill in", always noted in the chat; never *change*.
4. **Own web interfaces of services** (not their panels) stay out for now; the panels
   are where OpsTend and Zorec work.
5. **Marks on the topology** use the element hooks excaliplant has since 1.11.0.
6. **Order**: elements and the new look together, page group by page group.
7. **OpsTend's own settings become described items from the server** (13 tabs), so
   "Zorec can set every setting" holds for every page.
8. **Only a person**: the list in section 4 (approve and reject, secret values, sign-in
   and second factor, roles, users and tokens, unseal, data key, emergency mode);
   anything in doubt goes on the list.
9. **Changes that are no job today**: settings and policies saved directly become jobs;
   throwing a proposal away, tests and checks, and one's own view stay direct, and for
   Zorec they stop at the confirmation.
10. **Typed text and the language model**: by default only "filled" and the length go
    out, unless the field allows its value. This is a setting: the owner can switch on
    "share typed values" for all fields that are not secret. Secrets and passwords stay
    out in every case; no setting and no element changes that.
11. **Marks live as long as the page view** and are not stored.
