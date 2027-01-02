# A machine and its identity

Two rules for everything that stands on a host: which one is meant, and what happens to a machine that an order makes.
Objects and modes: [apps.md](apps.md) 2 and 4.7. Ports: [contracts.md](contracts.md) 7. Marks: [contracts.md](contracts.md) 2.1.

## 1. Which one is meant

Hosts give numbers again, people rename, and a copy of a machine carries the mark of the first. So neither number, name nor mark alone says which one it is.

- Identity is the `Binding`: the mark **and** the `native_id` under which it was made or adopted. The server that acts reads both at the real thing, in the same step and before the act: start, stop, power, `exec`, console, snapshot, rollback, removal.
- A name is only shown. A renamed machine is still the same one.
- The number belongs to something else, the mark is missing or names another fleet, application or order, or two things carry the same mark: `conflict/identity_mismatch`, nothing happens, and a finding names what was found. Ways on: assign the right one, or keep it and remove only the application.
- A machine with another `native_id` and our mark, for example after the host restored it, is assigned by a person.
- The receipt of a power cut names mark and `native_id` as read before the cut; otherwise it is no evidence for a `StopProof`.
- A driver this version does not know is `unsupported`: its machine is shown, and never treated like one of another driver.

## 2. A machine made for one application

It is made and removed by steps of the order that needs it ([flow.md](flow.md) 4.1, phase 1), never by something that runs beside the order.

| Operation | Rule | Repeat, `observe` |
| --- | --- | --- |
| `machine.create` | sets the mark, with application and order, in the act that creates the machine; no autostart | `read_first`; looks for the mark of this order |
| `machine.join` | the invitation belongs to this order and ends with it, and as soon as the order returns; a machine that comes later is refused | `read_first`; looks for the node |
| `machine.remove` | obstacles and identity (1) first → delete → close node and invitation | `safe`; gone already is success |

- **After a cut** the order goes on with the machine it finds by its mark, or takes it away. Nothing is left to a person to delete by hand.
- If deleting fails, the node and the object stay, so no machine runs unseen, and the order says so. The application is back before that: removal is the last step of the way back.
- A machine in which people wrote is not removed by a way back; its data follows [storage.md](storage.md) 4.4.
- A new attempt is offered when the way back has ended.
- **Fixed address:** the preview names the name servers the machine will ask: those of its site, else those its server really asks. An address that only the server itself can reach is refused in the preview, with the remedy.
- **Ports** are checked at the address of the machine. Those of its server count only with `placement: shared`.

## 3. Invariants

| No. | Invariant |
| --- | --- |
| MAC-1 | No machine, container or volume is started, stopped or removed by number or name alone |
| MAC-2 | When an order has ended, every machine, node and invitation it made belongs to an object, or is gone |
| MAC-3 | No node leaves the fleet for the removal of its machine before the machine is gone |
| MAC-4 (security) | An invitation made by an order admits nobody after the order has ended or while it returns |

## 4. Test cases and phase

| Level | Cases |
| --- | --- |
| 2 | every pair of mark and `native_id`: same, other, missing, twice, other fleet |
| 3 | cut before, during and after `machine.create`, `machine.join` and `machine.remove`; the machine joins after its order has ended |
| 5 | both machine drivers: number given to a foreign machine, renamed machine, copied machine, restored machine; failure at the first start and at joining |
| 7 | real hosts: install and remove beside a foreign machine with a mark and one without; break off, then again with success; move there, change of leader in the middle, back; cut the network of the machine and power it off; server with a local name server only; port of the server in use |

Identity of containers and volumes: N1. Machines: N3.
