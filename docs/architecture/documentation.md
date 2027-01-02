# Documentation, demo and public papers

What people read before and beside the app. Folders and releases: [repo.md](repo.md).

## 1. Guide and pictures

The guide lies in `docs/<area>/`. Each step names the element of the app it speaks of by its registered name. At each release a run opens the real app with the data of the demo, walks through every step, and takes the pictures. If an element was renamed or removed, the run fails; no picture is made by hand.

## 2. Translated pages

Every page exists in all five languages with the same headings, code blocks and links. The web site is built in the gate; a dead link, a missing page or a missing heading turns it red. Languages no native speaker has read say so.

## 3. Online demo

The web site shows the real web app with recorded, invented data. Orders can be previewed and approved and run through their states, but nothing leaves the browser; an action the recording does not hold says so.

Zorec answers there only after a button names the size of the model and the person presses it. The model is small and runs in the browser. Its file is accepted only with the expected size, SHA-256 and layout; what is typed is sent nowhere; one click removes the file.

## 4. Public papers

| File | Says |
| --- | --- |
| `docs/threat-model.md` | who attacks, what each can reach, what stops them, what nothing stops; each statement names its invariant |
| `docs/capabilities.tsv` | every capability with area, fate, place in the specification, phase and test. `fate`: `keep` as it is, `better` the same purpose in a better way, `detail` decided while building, `obsolete` its reason is gone. `spec` is `later` where the specification follows |

A phase ends only when each of its rows in `docs/capabilities.tsv` has a passed test.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| DOC-1 | No release has a guide step whose element the app does not have |
| DOC-2 | Every page exists in every language with the same headings, code and links |
| DOC-3 (security) | The online demo sends nothing to any server but the one that delivers its files |
| DOC-4 (security) | A model file with another digest is never loaded |

## 6. Test cases and phase

| Level | Cases |
| --- | --- |
| 1 | translated page without a heading; dead link; row of the list without phase or test; invariant named in the threat model that does not exist |
| 9 | every step of the guide in the running app; renamed element turns it red; demo: preview, approve, an action without recording |
| 10 | demo: all requests recorded while approving and asking; model file changed by one byte |

List of capabilities: N0 · threat model: N1, renewed in each phase · guide, pictures, translated pages, demo: N6.
