# OpsTend in its own container

On a Proxmox VE server the controller of OpsTend can run in its own unprivileged
container instead of on the server. The controller has full rights in the fleet, so in a
container it is separated from the server; the server keeps only the agent (the root
helper). The way "controller on the server" stays available and selectable.

## New installation

On a Proxmox VE server the installer preselects the container (`--core guest`); on a
terminal it asks once. `--core vm` makes a VM instead of a container (the controller's
then runs in a VM with its data on a second disk). `--core host` installs the controller on
the server as before.
Before it makes the guest, the installer names the fixed address the guest gets and lets you type
another one (`--guest-address 192.168.1.50/24` without the question). Pick one your router does not
hand out by itself. At the end it prints the certificate's fingerprint and how to see the setup
code again. Proxmox VE installed from its own image has no `sudo`: run the command as root, without
it.

If the guest cannot be made, the installer asks whether to set OpsTend up on the server instead;
answering no leaves nothing set up, and running it again offers the guest again. Without a
terminal it sets OpsTend up on the server and says so.

OpsTend then has an address of its own: the installer's link names it, and that is where you
open OpsTend and where other machines join it. The server's address does not lead to it.

## This server in the fleet

After making the guest the installer adds the server itself: its agent runs there already, and
it joins as a managed node, without a vote and without a copy of the fleet's data. The installer
asks first on a terminal; `--no-server` leaves it out, also without one. Without the server there
is no place for OpenBao, and OpsTend can neither run applications on it nor make Proxmox guests.

This one server, and no other managed node, may run the system services such as OpenBao: whoever
is root on it can read the guest anyway. OpsTend knows it by the way it got its join code: only
root on the server can reach into the guest, where `opstend carrier` asks the running OpsTend with
a key that only root and OpsTend can read.

A container that has no user ids to give to applications of their own (an unprivileged LXC)
cannot run Podman applications; OpsTend says so and offers the server.

## An earlier installation

Run the installer on the Proxmox server again. It says what it does, removes a forward of the
server's ports that older versions made (with it the server could not join and OpsTend saved
nothing any more), updates OpsTend in the guest and adds the server. It can be run any number of
times, and nothing is set up anew.

## Container or VM

The container is the default. A VM (`kind: vm` in `POST /api/core/move`, `--core vm` in the
installer) is made by the same fixed command as every service's VM (`guest-vm`): the pinned
Debian image, a system disk and a second disk of its own that holds OpsTend's data. The
server logs in once with a key made for the move to install OpsTend and copy the data; that
login is removed when the move is final. Proof, deadline, way back and hold time work the
same for both.

## Moving an existing installation

Under **Settings** the API route `POST /api/core/move` prepares a job that always waits
for a person. Its preview names the container, its address, the memory and disk, the
deadline and how long the old copy is kept.

1. **Prepare**: the container is made (`opstend` pool, tag, start at boot, the data on
   its own volume `mp0` of the Proxmox storage) and the same OpsTend version is
   installed in it. Nothing changes for anybody.
2. **Cut over**: OpsTend stops for a few minutes while its data are copied. The old
   address and ports (web, cluster, VPN) are forwarded to the container, which also
   gets a name in the Directory DNS (its node name, `opstend-core` by default).
3. **Settle**: the server joins the fleet as a managed node (`<name>`, no vote) and
   keeps the agent.

### The way back

The server holds the way back, like "commit confirmed". The new controller proves that
it is healthy (leader, writable store, agent reachable, its own record updated) by an
answer only it can compute from a key the server left in its data. The server asks every
five seconds. If the proof does not arrive within the deadline (10 minutes by default),
or any step fails, the server stops the container, removes the forward, restores the old
data and settings, brings the VPN back and starts the old controller. Everything done
in the new controller in between is lost. The same happens after a reboot of the server
(a one-minute sweeper). With confirmation by a person (`confirm: person`) the proof is
given only after a click on `POST /api/core/move/confirm`.

After the move the old copy is kept for 14 days (`hold_days`, 0 deletes it at once).
Until then **Go back** (`POST /api/core/move/back`) restores it; **Delete the old copy**
(`POST /api/core/move/cleanup`) ends the hold early.

### What changes

- The controller reaches the server's agent through the managed node, so commands that
  need root on the server (Proxmox guests, firewall, services) go through the cluster.
- Peers at other sites and outside VPN peers need the container's address for the
  cluster port; integration URLs in the store must not point to `localhost`.
- Address, ports and the VPN hub address of the server keep working through the forward.
