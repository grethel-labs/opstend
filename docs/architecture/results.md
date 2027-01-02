# What a result must say

Two rules for every area, because a wrong "done" and an error without a way on cost people the most time.
States of an order: [kernel.md](kernel.md) 2.3. Form of an error: [api.md](api.md) 3.2.

## 1. Success names its measurement

An order ends `succeeded` only with at least one measurement for each target its plan changes. A measurement says:

| Part | Meaning |
| --- | --- |
| what | the value read, such as version, answer of the page, rule in force |
| target | the object it was read at |
| where from | the server, external system or store that read it |
| when | after the last change to this target. Both times come from the clock of the leader; for the measurement it is the moment it asked for it, not the one the server reports |

- **At the target** means where the effect is used: a published name from outside, a permitted way from inside the application, a version as the target reports it, a renamed object in the store.
- The receipt of the step that made the change is no measurement, nor is the word of a driver about its own success.
- The **interruption** of an application is measured as well: from `net.close` to the first good answer from outside after `net.open`. The run time of a stop is not it.
- If the value is missing, old or `Unknown`, the order does not end: it is measured again within its patience, then it is `halted` and says what could not be measured from where. A person may accept that; then it ends `failed` with `unclear`, never `succeeded`.
- Pages, messages, command line and Zorec show the same sentence: what was measured, where, when. None of them writes "done" from a stored wish.

The result type of an order has no form of success without measurements, so code that skips them does not compile. Each operation names in its description what is measured and from where; the gate refuses one without.

## 2. An error names the way on

Every error a person, a program or Zorec sees has at least one entry in `next`, the best first. An entry is one of two:

| Entry | Holds |
| --- | --- |
| a way on | who can do it, a sentence, and if there is one the operation with its target |
| nothing to do | the sentence "Nothing to do, because …" with the reason, for example that OpsTend tries again by itself at a named time |

- "Nothing to do" is a registered text of the area, chosen by the code that knows the reason; there is no general one.
- An empty `next` is an error of OpsTend. Inside, a `Failure` may still lack it; the border of the API, where it becomes an answer, cannot build one without. At run time the answer then is `failed`, names the log of the order as the way on, and a finding is opened.
- **A way on is open:** an operation in `next` is one OpsTend would accept now for this target (`can`), and its sentence fits the flow it stands in. A move never advises to install again, and a field is named only where it exists.
- A halted order, a refused button and a finding follow the same rule.

## 3. Invariants

| No. | Invariant |
| --- | --- |
| RES-1 | No order is `succeeded` without a measurement at each changed target, later than the last change to it |
| RES-2 | Every shown success names what was measured, where and when |
| RES-3 | No answer with an error, no halted order and no finding leaves the API with an empty `next` |
| RES-4 | No operation named in `next` is refused at once for a reason known when it was named |

## 4. Test cases and phase

| Level | Cases |
| --- | --- |
| 1 | success without measurement and answer without `next` do not compile; operation without a described measurement |
| 2 | random answers of steps: `succeeded` never with a missing, old or `Unknown` value |
| 4 | a fault planted behind each operation: every answer has a `next`, and the operation it names passes `can` and the preview; an empty one is refused by the schema |
| 5 | driver that reports success and changes nothing: the order is not `succeeded` |
| 7 | interruption of a move shown by the order against one measured by another computer |
| 9 | each error of the ten main ways: a person names what to do now |
| 13 | built-in errors: receipt taken as measurement, time of the order taken as time of the measurement |

Types, border and schema: N1, before the first flow is shown. Each further operation brings its measurement with it.
