# Design: the look of the web app (hand-drawn, "Skizze")

Status: built. Approved by the owner on 2026-12-22; the packages of
[section 18](#18-how-to-build-it-elements-and-look-together) are done.

Where the build differs from this design:

- Besides Zorec's figure one sign of work runs without end: the spinner (its time is in
  `look/motion.css`).
- The faces of Zorec that stay from before keep their loops in `components/mascot/mascot.css`.
- The pictures of the README and the guide are taken from the demo by the documentation
  workflow, not kept by hand.

Mockups: boards *Richtung D · Skizze* (rounds 2 and 3), *D · Skizze, Schlussfassung* and
*D · Skizze, Bewegung* on the design canvas, with a clickable prototype (one HTML file, invented data).
Goes together with the [element system](design-element-system.md): both replace the
same base components, so they are built once, page group by page group.

## 1. Why

The owner's order of 2026-12-21: every page works on a phone, and the web app gets a
look of its own, simple but with character. Three first directions were turned down as
looking like any generated interface ("no personal note"). Of the second three the
owner chose the hand-drawn one and approved it on 2026-12-22 with these additions:

- marks have the shape of what they mark, lie behind it and are a little larger;
- more drawing with meaning on every page, not only rows of text ("richer everywhere");
- areas move out of "More" into the navigation when the screen has room;
- newcomers get a first overview;
- Zorec's figure stays at the bottom right on every size and opens his window there;
- Zorec's sixteen poses and his cable hold;
- after the final version (2026-12-22): "otherwise I am content with the design", what
  was missing is movement: transitions, Zorec's animations, a ground behind him for
  each mood as before, and his messages typed very fast instead of just appearing
  (section 11).

The look is built from things the owner already made: the pen of
[excaliplant](https://github.com/grethel-labs/excaliplant) (rough.js and Excalifont)
and the Zorec figure. Nothing in it is decoration without a meaning.

## 2. Goals and non-goals

Goals:

- One look for every page, including the panels of services, on phone, tablet and PC,
  light and dark.
- Everything that works on a PC works on a phone, arranged differently. No function is
  removed to make the phone simpler.
- Accessibility stays where the tests hold it today (WCAG 2.2 AA), see section 12.
- The drawing and the movement never slow a page noticeably, see sections 11 and 13.
- Clean modules: pages do not call the pen; they use base components and say what a
  thing is.

Non-goals:

- No new functions. The first overview and Zorec's place are new arrangements of what
  exists (first steps, Zorec's panel).
- The own web interfaces of services keep their look; only their panels inside OpsTend
  follow this one.
- No theme chooser. Light and dark follow the system, with the existing switch.

## 3. The pen

Every outline, line and filling of the interface is drawn by one pen: rough.js 4.6.6,
the same library and settings family excaliplant uses for topology.

| What | Rule |
|---|---|
| Outlines | Boxes, buttons, fields, pills, cards, the frame of the map, sheets: a rough rectangle, pill or ellipse drawn at the real size of the element after layout. |
| Lines | Dividers of rows, the edge of the navigation, the line under the tabs. |
| Fillings | *solid* for filled things (primary button, notes), *hachure* for "look here" (a problem, the flag of an application), *zigzag* for the selected entry of the navigation and a chosen chip. A filling always has a meaning; none is used as a background pattern. |
| Roughness | 0.85 for small shapes, 1.15 for shapes wider than 260 px, 0.5 for small signs inside a shape. Stroke 1.6 px, 2.2 px for marks and Zorec. |
| Steady strokes | Every shape gets a fixed seed from what it is (kind and place in its list), and the random source is seeded with it while it is drawn. The same element looks the same after every repaint, on every device. Nothing jitters. |
| Colours | The pen writes no colours into the drawing. Strokes and fillings read CSS variables (`--rs`, `--rf`, `--rw`), so light, dark and states are a matter of CSS. |
| Native controls | The pen draws *around* native controls. A button stays a `<button>`, a field an `<input>`; their own border is transparent, the focus ring is the browser's. |

What is *not* drawn by hand: text for reading (see section 4), icons (the existing
set), the eyes of Zorec (clean strokes, they are his light), code and addresses.

## 4. Type

| Use | Face |
|---|---|
| Headings, buttons, navigation, chips, state words, Zorec's speech, labels inside drawings | Excalifont (the file excaliplant ships), weight 400, never synthesised bold |
| Text for reading: descriptions, table cells, form labels and help, numbers in tables | the system sans-serif, as today |
| Code, addresses, names of variables | the system monospace |

No text is smaller than 12 px. Handwriting is not used for anything a person has to
read at length or compare digit by digit.

## 5. Colours

The tokens keep their names and meaning; the values move a little towards more
contrast, and three are new (`--note`, `--focus` as its own token, `--line2`).

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#f7fbfa` | `#111827` | the page, paper |
| `--card` | `#ffffff` | `#18222f` | sheets, the inside of fields |
| `--fg` | `#172e32` | `#f7f8fa` | text, the main stroke |
| `--muted` | `#3f6261` | `#bfd1d3` | secondary text |
| `--line` | `#b9d2cd` | `#2c4a50` | light dividers |
| `--line2` | `#427d77` | `#7faeae` | strong lines, outlines of quiet things |
| `--accent` | `#0b7168` | `#2db8a8` | primary button, applications, the chosen thing |
| `--on-accent` | `#ffffff` | `#06201d` | text on accent |
| `--soft` | `#d6f1e9` | `#143a3b` | accent as a surface |
| `--note` | `#fff3bf` | `#3b3515` | what waits for a person (the yellow note) |
| `--focus` | `#1d4f8f` | `#8fc1ff` | focus ring |
| `--ok` / `--ok-soft` | `#0b6b3a` / `#e1f3e8` | `#6ce9a6` / `#12301f` | in order |
| `--warn` / `--warn-soft` | `#8a4b00` / `#fdf0d5` | `#fdb022` / `#33270f` | flagged |
| `--bad` / `--bad-soft` | `#b42318` / `#fde7e6` | `#ff8a80` / `#3a1a17` | problem |
| `--info` / `--info-soft` | `#1d4f8f` / `#e3effb` | `#8fc1ff` / `#14283f` | running, edited |
| `--idle` / `--idle-soft` | `#4d5e5b` / `#eaefee` | `#a9b8b5` / `#1d2a29` | off, unknown |

Every pair of text and ground used in the prototype has a contrast of at least 4.5:1
(3:1 for large text); the prototype's checker measures this for 23 states in both
themes. A state is never told by colour alone: it has a word and a sign as well.

## 6. Marks

The model of marks (six kinds, who sets them, how long they live) is in the
[element system](design-element-system.md#marks). The look decides how they are seen:

- A mark has **the shape of the marked element** (box, pill, circle, row, map node),
  lies **behind** it and is **5 px larger** on every side (`--mark-gap`): with 6 px the marks
  of two neighbours 10 px apart run into each other. There is no general ring.
- The kind is in the stroke and the filling, and in a small badge at the upper right
  corner; colour comes on top.

| Kind | Stroke and filling | Badge |
|---|---|---|
| important | solid, filled with `--soft` | → |
| edited | solid, not filled, `--info` | • |
| missing | dashed, `--warn` | ? |
| problem | double, hatched, `--bad` | ! |
| new | dotted, `--accent` | + |
| done | thin and light, filled with `--ok-soft` | ✓ |

- Zorec has no sign of his own for pointing. He sets these marks, like forms and the
  tour do.
- On the topology the mark is drawn into the diagram around the node, through the
  element hooks of excaliplant.
- At the edge of the screen the badge moves inwards; a mark never causes sideways
  scrolling.

## 7. Richer: drawing with meaning

Rule for every page: **where a page says how things hang together, it draws it**, and
the rows stay underneath for looking things up. More detail never means more ornament.

A drawing is right for a page when it answers one of these questions at a glance:

| Question | Drawing | Where (examples) |
|---|---|---|
| Where is it, what is it connected to? | boxes for machines with the applications inside, arrows for what flows | overview of an application, details of a system, public access, storage and backups |
| Where does it stand on its way? | stations on a line, each with its sign and with who did it when | every job (preview, approval, run, check), updates, restore tests, moving an application |
| What kind of thing is it? | the node shows it: machine with two trays, switch with ports, cloud, application | network map, cluster, systems |
| What happened over time? | a line with stations, newest on top; filled = OpsTend by itself, yellow = a person | history of an application, log, recovery |
| How steady is it? | bars of the last hour or day; a gap stands out | topics of a broker, backups, availability checks, sensor data in panels |
| What waits for me? | a yellow note with the way of the job on it | Operations, Jobs |

Rules that keep it honest:

- A drawing is built from the same data as the rows under it and from the same
  elements; everything in it can be clicked, marked and read by Zorec.
- A drawing has a text alternative that says the same (`role="img"` with a sentence, or
  real elements inside).
- On a phone the same drawing runs top to bottom; arrows turn downwards. Nothing is
  left out.
- A page with nothing to draw (a plain list of tokens) stays a list. An empty state
  shows Zorec in the fitting pose and one sentence.
- `Stations` and `Beat` only say how far something is (`done`, `total`, `label`). A way
  whose steps have names, signs and who did it when is a `Flow`.
- Panels of services get the same drawings from data: the panel standard already has
  facts, tables and states; the kinds "flow" and "timeline" are proposed as an addition
  with the element work (panel v1.1), not required for the first step.

The Operations page stays as approved in round 2.

## 8. Navigation by room

One rule, asked of the room and never of the kind of device:

| Width of the app | Navigation | How many areas are shown |
|---|---|---|
| from 1100 px | full rail on the left, with groups | all |
| 700 to 1099 px | narrow rail of signs with short names | as many as fit the height: a row is 66 px (54 px when the app is lower than 600 px), one row is kept for "More" |
| below 700 px | bar at the bottom | one per 76 px of width, one place is kept for "More" |

"More" lists only what did not fit, plus the groups that are never in the short
navigation (system services, pinned applications, help). The order of the areas is
fixed, so an area does not jump when the window grows: Operations, Systems,
Applications, Jobs, Network, Security, Updates, Subscriptions, Cluster, Settings.
With today's screens: a tablet upright shows all ten, a phone four and "More".

The sections of applications in the navigation
([design](design-app-sections.md)) live in the full rail and under "More"; this rule
does not change them.

## 9. The first overview

- **The sheet** ("Your fleet on one sheet") is where a new person lands: one page that
  answers five questions with a drawing each. What is all this? What do I have to do?
  What happens by itself? Is something wrong right now? Where do I find what?
  Everything on it is real data and can be clicked.
- **The tour** is a button on the sheet: six steps over the real pages, Zorec shows
  with the marks of section 6. The tour card takes its own room under the page and
  never lies over what it shows. "End" is always there; going somewhere else ends it.
- **Switching off**: "Do not offer at the start again" on the sheet. After that the
  start page is Operations; the sheet and the tour stay under Help and in Zorec's
  window. The choice is stored per person (where "first steps" is stored today).
- It replaces the card "first steps" on Operations; its items move onto the sheet under
  "What do I have to do?".

## 10. Zorec

- **His place**: the figure stands at the bottom right on every size, as the button
  `zorec-fab` does today, and opens his window there (Ctrl+Shift+K as today).
    - PC and tablet: the window is docked at the bottom right; the page behind stays
      usable.
    - Phone: the figure stands above the bottom bar; the window comes up from the
      bottom.
    - The figure moves above the save band when that appears. Every page leaves 96 px
      of room at its end, so nothing stays covered. While his window, another sheet or
      the tour is open, the figure is not shown twice.
- **The line at the top** of a PC is the search only (magnifier, Ctrl+K), without the
  figure, so there are not two Zorecs. Enter there opens his window with what was typed.
  On a phone there is no second button; search and question are one field in his
  window. (Decided with the final version.)
- **Nothing under him is lost**: where a page has controls in the bottom right corner,
  they give way. On the network map the zoom buttons move to the left when the map is
  lower than 420 px (a phone held across), so the figure never lies over them.
- **Poses**: sixteen, with the whole body: calm, waves, listens, thinks, looks up,
  points, waits for you, works, checks, done, problem, no connection, own mistake,
  looks away (while a secret is typed), maintenance, dozes. Which one he takes follows
  from the state of the app (a job waits, a job runs, the page is the map, a secret
  sheet is open), not from a timer. A pose never is the only carrier of a message: what
  it says is also in text.
- **Moods and their ground**: the ten moods of today stay, with today's rule for which
  one holds (`mascot/status.ts`: problems first, then running work, then decisions;
  "healthy again" for 15 seconds after the last problem; dozing after 45 seconds of calm
  without input). Behind the figure (at the bottom right, at the head of Operations, in
  his window) lies a round ground that says the mood: a colour, and a filling or stroke
  that tells it without the colour.

    | Mood | Pose | Ground |
    |---|---|---|
    | calm | calm | plain, one stroke |
    | dozing | dozes | wide dots, thin stroke |
    | waits for you | waits, holds the note | yellow like the notes, wavy lines |
    | working | works | level lines |
    | maintenance | maintenance | cross-hatching |
    | flagged (one problem) | problem | wide slanted hatching |
    | several problems | problem | dense hatching, double stroke |
    | no connection | no connection | empty, dashed stroke |
    | healthy again | done | dashed hatching |
    | own mistake | own mistake | dense dots |

    The colours are today's mood colours for light and dark, except "waits for you",
    which takes the yellow of the notes (today purple), so that what waits for a person
    has one colour everywhere (decided by the owner, 2026-12-22, with the whole
    table). The name of the mood is part of the figure's accessible
    name ("Ask Zorec · waits for you").
- **The cable** from his port is his one arm: it holds the note, points, plugs in.
- **Drawn by the same pen**; the eyes stay clean strokes.
- Today's faces (`mascot/art.ts`) stay as the eyes of the new poses; nothing of the
  current figure is thrown away.

## 11. Motion

The system should look alive without getting in the way. Movement is short and calm,
says what just happened, and is never needed to understand a page. (This section is
decided: the owner approved it on 2026-12-22 with the board *D · Skizze, Bewegung*.)

### One set of times and curves

| Token | Value | Use |
|---|---|---|
| `--t-fast` | 120 ms | something leaves; a button gives way |
| `--t-mid` | 180 ms | a page, a tab, the save band, a toast come in |
| `--t-slow` | 240 ms | a sheet comes in; the pen draws a mark |
| `--e-out` | `cubic-bezier(0.2, 0.8, 0.2, 1)` | coming in |
| `--e-in` | `cubic-bezier(0.4, 0, 1, 1)` | going out |
| `--e-pop` | `cubic-bezier(0.3, 1.5, 0.5, 1)` | a badge, a change of pose (a small bounce) |

No component names a time or a curve of its own.

### What moves, and how

| What | Movement |
|---|---|
| Change of page | the new page comes in from 8 px below and fades in (`--t-mid`); yellow notes follow 50 ms apart with a small turn |
| Tab | the content comes in from 10 px at the side; the stroke under the tab is drawn |
| Sheet | from below on a phone (`--t-slow`); Zorec's window on a PC grows out of his corner; closing takes `--t-fast` |
| Mark | the pen draws it: the stroke runs once around the element (`--t-slow`), then the filling and the badge come. Dashed and dotted marks fade in. |
| Save band | slides in from below; Zorec's figure moves up at the same time |
| Tour | the text of the card is typed, the marks are drawn in |
| Toast | comes in from below, goes by fading |
| Button, chip | gives way a little when pressed (`--t-fast`) |
| Navigation | the hatching behind the current entry fades in |

### Zorec is alive

- **Change of pose**: the new pose comes in with a small bounce (`--t-mid`, `--e-pop`);
  the ground behind him fades to the new mood (`--t-slow`).
- **Idle**: he blinks and breathes; the light of his port flickers now and then; his
  eyes follow a mouse that comes within 160 px of the figure (as today's `useGaze`).
- **Working**: while a request to him runs he thinks, then looks things up; when the
  answer is there he shows "done" for about two seconds.
- **Events**: a job waits (he holds the note), a job is approved (done), a problem
  (he shakes once), no connection (the cable hangs), a secret is typed (he turns away).
- **Dozing** after 45 seconds of calm without input; a movement of the mouse or a key
  wakes him. Both times are today's (`SLEEP_AFTER_MS`, `RECOVERY_MS`).
- His loops are the only ones in the app that run without end, and they stop while the
  page is not visible.

### Typed sentences

What Zorec says (the bubble on Operations, his window, the tour card) is written very
fast instead of appearing:

- The whole sentence takes **0.4 to 0.8 seconds**, whatever its length (9 ms a
  character, kept within those two limits).
- **No line moves**: the whole text is in the element from the first frame; the part not
  typed yet is there but not visible. Typed text is not hyphenated automatically, so a
  line breaks the same way while it is typed and after.
- **A click or any key** shows the rest at once.
- **A screen reader** gets the sentence once and whole (a polite live region holds the
  full text; the typed letters are hidden from it).
- **What he is doing**: while an answer is prepared, his window shows up to three short
  notes ("reads the open jobs …", "searches the documentation …"). They go when the
  answer comes, and the answer is typed in the same place, so nothing below moves. This
  is the place for real intermediate steps when answers are streamed (the design
  "Einblick" defines them); with real streaming the typing follows the text as it
  arrives and never holds back text that is already there for longer than 0.8 seconds.

### Rules

- With **"reduce motion"** set in the system nothing moves and everything is there at
  once: no animation, no transition, sentences complete, marks complete. Every pose is
  readable as a still.
- Only **transform** (translate, scale, rotate), **opacity** and the **stroke offset**
  of a mark are animated: nothing that makes the browser lay the page out again. The
  stroke offset repaints a small area and is limited to marks and the stroke under a
  tab.
- Movement **never blocks**: a click during a transition works; a sheet that goes out
  takes its 120 ms without holding the page behind it.
- **No layout jumps**: what comes in has its final place and size from the first frame.
- On a **very large page** (more than 6,000 elements in the document, for example a
  list of every guest of a large fleet) transitions of pages and tabs are left out;
  Zorec and the typing stay.
- **Budget**: a transition adds no work on the main thread beyond the paint it
  accompanies; while a transition runs, no frame takes longer than 16.7 ms because of
  it on a mid-range phone (measured as desktop Chromium with the CPU slowed four
  times). In the prototype: typing, drawing a mark and Zorec's idle hold 16.7 ms a
  frame; the one long frame at a change of page (50 to 83 ms) is the prototype
  painting the whole page again, which the app does not do (section 13).

## 12. Accessibility

- Targets for touch are at least 44 × 44 px; nothing scrolls sideways at 320 px width
  and above; text at least 12 px.
- Focus is the browser's ring in `--focus`, 3 px, outside the drawn outline.
- The drawn shapes are `aria-hidden` and take no pointer events; the element under them
  is the real control.
- Reduced motion: section 11.
- Windows high-contrast mode (forced colours): the drawn shapes are hidden and the
  native borders come back. To be built and tested, not in the prototype.
- Marks: section 6 (never colour alone). Moods: section 10 (never colour alone).
  Drawings: section 7 (text alternative).

## 13. Speed of the pen

Measured in the app by `elements.perf.spec.ts` (Chromium, the demo with 200 machines):

| What | Median | 95th percentile | Budget |
|---|---|---|---|
| A shape for the first time | 0.23 ms | 0.55 ms | 1 ms |
| The same shape again | under 0.01 ms | under 0.01 ms | 0.05 ms |
| 150 outlines on top of the first paint of a page | 29 ms | 50 ms | 50 ms |
| The index after a change (measured as ten changes in a row) | 1.2 ms | 1.6 ms | 3 ms |
| Marking one element | 0.06 ms | 0.1 ms | 0.5 ms |
| 5,000 plain facts as elements, against plain drawing | 13 % more | | |

The app does not draw everything again on a change. Budgets (the test scales them to the machine):

| Operation | Budget (95th percentile) |
|---|---|
| Drawing one shape the first time | 1 ms |
| The same shape again at the same size | 0.05 ms (from the cache) |
| First paint of a page: time the pen adds | 50 ms for up to 150 shapes; shapes outside the screen are drawn when they come near |
| A change of one element (state, size) | only that element is drawn again |
| A change of theme or state colour | 0 ms of drawing (CSS variables) |
| React renders caused by the pen | 0 |
| Size of the pen in the bundle | rough.js is in the bundle already (excaliplant depends on it; about 9 kB compressed); Excalifont 25 kB as woff2, loaded once |

How it is kept:

- A cache by shape, size (rounded to whole pixels), filling and seed. Rows of a list
  mostly share their size, so a list of 500 rows draws a handful of shapes.
- One shared `ResizeObserver` for all drawn elements and one `IntersectionObserver`;
  drawing happens in a frame callback, in batches, never while React renders.
- Before the first drawing an element shows a plain CSS border of the same colour, so
  nothing jumps and a page is usable at once. The same border is the fallback when the
  budget is exceeded (very long lists) and in forced colours.
- The test of the element system (`elements.perf.spec.ts`, the demo with 200 machines
  and 800 guests) also measures the pen against these budgets.

## 14. Modules

Beside `web/src/elements/` of the element system:

```text
web/src/look/
  tokens.css        the tokens of section 5, light and dark
  pen.ts            rough.js behind one function: shape, size, filling, seed -> paths; the cache
  shapes.ts         the shapes by name: box, pill, circle, underline, arrow, bubble, lines
  Sketch.tsx        draws the outline of its parent; the observers; the CSS fallback
  marks.css         the six kinds of section 6
  drawings/         Flow.tsx, Stations.tsx, Timeline.tsx, Beat.tsx, HostBox.tsx (section 7)
  motion.css        the times and curves of section 11 and every keyframe
  motion.ts         what is new after a change, reduced motion, the pause while hidden
  Typed.tsx         a sentence that is typed (section 11)
  zorec/            poses.ts (16 poses), moods.ts (ground per mood), Figure.tsx, cable.ts, zorec.css
```

- Pages import base components (`Button`, `Field`, `Section`, …) and drawings. Only
  base components and drawings import `Sketch`; nothing outside `look/` imports
  rough.js. The lint rule of the element system is extended by this.
- A base component declares its shape once (`shape: "box" | "pill" | "circle" | "row"`).
  The mark of an element uses the same shape, so the two cannot disagree.
- The rules of a base component are in a file beside it (`elements/parts/`,
  `elements/controls/`) and the tokens in `look/tokens.css`. `styles.css` still holds the
  frame and what single pages need; each page group takes its part along, and at the end
  only the frame is left.

## 15. Licences

| Part | Licence | Where it comes from |
|---|---|---|
| rough.js 4.6.6 | MIT, © 2019 Preet Shihn | already a dependency of `@grethel-labs/excaliplant` |
| Excalifont | SIL Open Font License 1.1 | the file excaliplant ships in `assets/fonts`, with its `LICENSE.txt` |

Both go into the third-party notices of the web app; the font is served from OpsTend
itself, never from another address.

## 16. What to do per group of pages

For every group: move to the base components (elements and look in one step), make it
fit the phone (the audit of 2026-12-21 lists what is wrong where), add the drawing
named here, keep every function.

| Group | Pages (`web/src/pages`, components) | Drawing to add |
|---|---|---|
| Frame | `App.tsx`, navigation, top line, `Zorec.tsx`, sheets, toasts | navigation by room; Zorec at the bottom right with poses and cable |
| Panels of services | `Panel.tsx` | facts, tables and states in the look; flow and timeline when panel v1.1 allows |
| Settings of an application | `Details.tsx` (settings and secrets), `AppControls.tsx` | marks on fields; where a setting acts, when it has a target |
| OpsTend's settings | `Settings.tsx`, `Notifications.tsx`, `SignInSecurity.tsx`, `AiSettings.tsx`, `AiKeys.tsx`, `ApiAccess.tsx`, `SecretsSettings.tsx`, `Integrations.tsx` | the same form as for applications; a station line where a setting takes a way (key rotation, sign-in) |
| Jobs | `Jobs.tsx`, `ApproveLink.tsx`, `SystemApprovals.tsx`, `StartJobs.tsx` | the way of a job with stations and who did what when |
| Applications | `Apps.tsx`, `AddSoftware.tsx`, `Details.tsx` (overview, history), `shop/`, `AppVersions.tsx`, `Backups.tsx` | where it sits and what flows; history as a line; versions as stations |
| Systems | `Infrastructure.tsx`, `AddHost.tsx`, `Cluster.tsx`, `ProxmoxClusters.tsx`, `Managed.tsx`, `Console.tsx`, `Screen.tsx` | machine as a box with its applications; adding a host as stations |
| Network | `Network.tsx`, `NetworkSources.tsx`, `Vpn.tsx`, `PublicEntry.tsx`, `Topology.tsx`, `Diagram.tsx` | nodes that show what they are, labelled weak links, legend; the way of a request from outside to the application |
| Operations and first overview | `Operations.tsx`, `FirstSteps.tsx`, new: the sheet and the tour | as approved; the sheet |
| Storage and recovery | `Storage.tsx`, `OwnBackup.tsx`, `Recovery.tsx`, `Island.tsx` | where copies go (machine, other machine, off site); restore tests as a line |
| Security and updates | `Security.tsx`, `Updates.tsx`, `VulnerabilityData.tsx`, `UpdateProblem.tsx` | an update as stations (sandbox, window, run, check); findings on the machine box |
| AI | `Inference.tsx`, `ModelService.tsx`, `WriteAdapter.tsx`, `subscriptions/` | which model answers whom; a swap as stations |
| People and entry | `Users.tsx`, `Login.tsx`, `Setup.tsx`, `SystemServices.tsx` | setup as stations with Zorec; follows [people in the Directory](design-accounts-directory.md) |

## 17. Tests

- **The rules of the look** as a test over every page of `e2e/pages.ts`, at five sizes
  (PC, tablet upright and across, phone upright and across), light and dark: no
  sideways scrolling, no target under 44 px, no text under 12 px, contrast, Zorec's
  figure over no bar, save band or tour card. The prototype's checker does exactly
  this for 23 states and is the model for it. Built as `e2e/look-rules.spec.ts`;
  the checks are functions in `e2e/look-rules.ts`. What a page that has not moved yet still
  breaks stands in `e2e/look-findings.json` with the package that repairs it.
- **Steady strokes**: the same page drawn twice gives the same paths (a unit test of
  `pen.ts` and one page in the browser).
- **Motion** (the prototype's `smoke.cjs` is the model): with "reduce motion" no
  animation runs and no element has a transition; a typed sentence is complete within
  0.8 s, its box never changes size and the browser reports no layout shift; the full
  text is in the live region at once; a click completes it; loops without end exist only
  inside Zorec's figure and are paused while the page is hidden; keyframes use only
  transform, opacity and the stroke offset (a check of `motion.css`); a page over the
  size limit gets no transitions.
- **Moods**: every mood has a ground that differs from every other without colour
  (compared as greyscale pictures), in light and dark.
- **Accessibility**: the existing `accessibility.spec.ts` (axe) stays green on every
  moved page; each drawing has a text alternative (tested by role and name).
- **Forced colours**: one test page with native borders visible and drawn shapes
  hidden.
- **Marks**: the test of the element system (every kind differs from every other
  without colour) uses the shapes of section 6.
- **Navigation by room**: a unit test of the rule (width, height → count) and a
  browser test at the three widths.
- **Speed**: section 13, in `elements.perf.spec.ts`.
- **Screenshots** of the documentation (`screenshot-shots.spec.ts`) are taken again at
  the end of each group; the guide's pictures follow.

## 18. How to build it: elements and look together

Rules: one group of pages per pull request and per chat; **never two chats on the same
files**; the base (packages 1 to 3) is finished and merged before any page group
starts; after that at most two page groups run at the same time, and only when their
files do not overlap (the table says with which). Every package keeps all existing
tests green and removes no function.

| # | Package | Files it owns | After | May run beside | Model |
|---|---|---|---|---|---|
| 1 | Ground: register, marks, `page.*`, the sorted list of changing calls; the pen, tokens (colours, times and curves), `Sketch`, `motion.ts`, speed test. Nothing on screen changes. | `web/src/elements/`, `web/src/look/` (new) | – | – | the strongest: it sets every later pattern |
| 2 | Base components in the look, each with its accessibility test; the lint rule warns | `web/src/elements/parts/`, `elements/controls/`, `ui.tsx`, `styles.css` | 1 | – | the strongest |
| 3 | Frame: navigation by room, top line, sheets and their movement, Zorec's place, poses, cable, moods, typed sentences | `App.tsx`, `Zorec.tsx`, `ZorecText.tsx`, `mascot/` | 2 | 4 | the strongest (Zorec's window and poses touch his chat) |
| 4 | Panel renderer: all pages of all services are elements in the look | `Panel.tsx`, panel fixtures | 2 | 3 | middle |
| 5 | Zorec reads the index, `page.mark`, `page.invoke`; old search as fallback | `Zorec.tsx` (context), `src/opstend/zorec/` | 3, 4 | 6 | the strongest (what reaches the model, person-only) |
| 6 | Settings of an application | `Details.tsx` (settings), `AppControls.tsx`, `config/` | 2 | 5 | middle |
| 7 | OpsTend's settings as described items from the server (13 tabs) | `Settings.tsx` and its tab pages, the settings API | 6 | 8 | the strongest for the server part, middle for the tabs |
| 8 | Jobs | `Jobs.tsx`, `ApproveLink.tsx`, `SystemApprovals.tsx`, `StartJobs.tsx` | 3 | 7 | middle |
| 9 | Applications | `Apps.tsx`, `AddSoftware.tsx`, `Details.tsx` (rest), `shop/`, `AppVersions.tsx`, `Backups.tsx` | 6, 8 | 10 | middle |
| 10 | Systems | `Infrastructure.tsx`, `AddHost.tsx`, `Cluster.tsx`, `ProxmoxClusters.tsx`, `Managed.tsx`, `Console.tsx`, `Screen.tsx` | 8 | 9 | middle |
| 11 | Network | `Network.tsx`, `NetworkSources.tsx`, `Vpn.tsx`, `PublicEntry.tsx`, `Topology.tsx`, `Diagram.tsx` | 10 | 12 | middle; the map with excaliplant hooks needs care |
| 12 | Operations, the sheet, the tour | `Operations.tsx`, `FirstSteps.tsx`, new pages | 9, 10 | 11 | middle |
| 13 | The rest: storage and recovery, security and updates, AI, people and entry | the remaining pages of section 16 | 12 | split into two chats by the rows of section 16 | middle |
| 14 | Close: the lint rule fails the build, `data-zorec` and the fallback go, panel v1.1 documented, screenshots and guide renewed | lint config, docs | 13 | – | middle |

Notes:

- `Details.tsx` is in packages 6, 9 and 10; package 6 splits it into one file per tab,
  so 9 and 10 no longer share a file.
- `Zorec.tsx` is in packages 3 and 5; 5 starts after 3 is merged. The steps of Zorec
  from the design "seeing what is done" (pull request 584) change the same file: they
  are built inside package 3 or between 3 and 5, never at the same time.
- "The lint rule warns" cannot be meant literally, because the lint of `web/` fails on
  warnings: the rule is an error with a list of the files not moved yet. Every package
  takes its files off the list, package 14 removes the list.
- Other work on the same files goes first or after, never beside: the memory bar on the
  host view (before package 6), the progress display on Jobs and Operations (after
  package 2, before 8 and 12).
- Packages 7 and 13 depend on the designs
  [people in the Directory](design-accounts-directory.md) and
  [sections of applications](design-app-sections.md); whoever builds those takes the
  base components from package 2 and tells the coordinator which pages they own, so
  they are taken out of the packages here.
- Each package ends with: the tests of section 17 for its pages, a look at its pages on
  a phone and a PC in the lab, and new screenshots.

## 19. Decided, and what the build settles

Decided by the owner (2026-12-22): the look "Skizze" as a whole; richer drawing
everywhere without a switch; the sheet as the entry with the tour as a button; Zorec at
the bottom right on phone and PC, his sixteen poses and the cable; motion as in
[section 11](#11-motion); the ten moods with their grounds; and **yellow for "waits for
you"** (instead of today's purple), so that what waits for a person has one colour
everywhere.

What is left are not decisions for the owner but things the build settles. Each has a
recommendation, which holds unless the coordinator says otherwise:

1. **Real devices.** The prototype was checked by its own checker and by eye, not on
   real devices. Recommendation: package 2 (base components) ends with a look on one
   real phone and one real tablet, light and dark, against the lab; what is found there
   is fixed in package 2, before any page group copies the pattern. After that each
   page group is checked in the browser at the five sizes of
   [section 17](#17-tests); a real device again only for the map and for Zorec's
   window.
2. **Text inside the topology.** The text that excaliplant draws is not covered by the
   contrast check. Recommendation: package 11 hands the colours of the look to
   excaliplant as its theme (ink, paper, the tones of the marks) and adds a test that
   reads fill and ground of the text in the drawn map and holds them to 4.5:1 in light
   and dark. If excaliplant cannot take a colour from outside, that is an issue in
   excaliplant, not a second set of colours here.
3. **Panel v1.1.** Drawing a flow or a timeline is new in the
   [panel standard](design-publishing-and-panels.md). Built as additive fields of a table
   (`draw`), as version 1.1: a panel that sends only 1.0 changes nothing. An earlier
   OpsTend refuses an adapter *file* that uses 1.1, and a fleet stores such an adapter only
   once every node reads it. Package 4 builds the renderer
   and writes the addition to the standard in the same pull request, so text and code
   cannot drift; package 14 only checks that the guide for services names it.
4. **Forced colours.** Recommendation: in forced colours the pen is switched off: no
   fillings, no hatching, borders and marks as plain system-colour borders
   (`CanvasText`, `Highlight`), the kind of a mark by its badge and text as always.
   Package 1 sets this in the tokens, package 2 tests it per base component. Nothing
   extra is drawn for it.
5. **Print.** Recommendation: not part of this build. One rule in package 1 keeps
   printing usable: on paper the navigation, Zorec and the save band are hidden, the
   paper is white, the ink black, nothing moves. Pages made for paper (a recovery
   sheet, a report) get their own design when someone asks for one.
