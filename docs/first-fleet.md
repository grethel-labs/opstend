# From install to a working fleet

**English** · [Deutsch](de/erste-flotte.md) · [Français](fr/premiere-flotte.md) · [Italiano](it/prima-flotta.md) · [Español](es/primera-flota.md)

This guide takes you from an empty machine to a fleet that looks after itself: one
controller, a second host, the system services, Zorec and the checks of the first day. It
follows a real installation of the current release on a fresh Debian 13 machine with a
second Ubuntu 24.04 machine; the times below were measured there. The same steps appear in
the app under **First steps** on the sheet **Your fleet on one sheet**; the **Operations**
page points to it until they are done.

## What you need

| Role | Memory | Disk | Notes |
| --- | --- | --- | --- |
| Controller | 2 GB, with the vulnerability data service (it reserves 1 GB and 2 processors) | 8 GB free under `/var/lib` for the vulnerability data service, plus your applications | any distribution below; it runs the web app, the automation, OpenBao and usually the vulnerability data service |
| Managed host | about 250 MB for OpsTend, plus its applications | a few hundred MB | Debian, Ubuntu, AlmaLinux, Rocky and other RHEL relatives, Fedora, openSUSE, Alpine, Arch, or Proxmox VE |
| AI on the CPU | 1.5 GB for the test model, 6.5 GB for Qwen3.5 4B | 0.4 GB or 2.7 GB for the model | answers slowly; good enough to try Zorec |
| AI on a GPU | 29 GB for Qwen3.6 35B-A3B, 45 GB for Qwen4 35B-A3B | 23 GB or 36 GB for the model | a GPU with a Vulkan driver (AMD or Intel are chosen by themselves) |

Debian 12 has two limits today: [applications with an allow list](compatibility.md#what-was-not-tested) cannot be installed yet, and no storage location can be added, so there is no backup outside the fleet.

Ports between your machines:

| Port | What | Who reaches it |
| --- | --- | --- |
| 8443/tcp | web app and API, also used to join | your browser, every node |
| 47471/tcp | cluster traffic (mutual TLS) | every node |
| 22/tcp | SSH, only while a host is added | the controller |
| 51820/udp | OpsTend's WireGuard VPN, only with external hosts | the external hosts |

On Proxmox VE without a subscription, turn the enterprise repositories off and the
`pve-no-subscription` repository on first (in the Proxmox web interface: node →
Updates → Repositories). Otherwise `apt-get update` fails with `401 Unauthorized` and
OpsTend cannot prepare the host for its containers.

## 1. Install

On the machine that becomes the controller:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

It took 16 seconds. The installer verifies the release, installs it into `/opt/opstend`,
starts the services `opstend` and `opstend-agent`, and prints the setup link, the
setup code and the fingerprint of the certificate. `sudo opstend setup-code` shows the
code again. More options are under [operations](operations.md).

## 2. The setup wizard

Open the setup link. The browser warns once, because OpsTend made its certificate itself:
compare the SHA-256 fingerprint with the one the installer printed, then go on.

![The first page of the setup wizard: a new OpsTend, connect to an existing one, or restore](first-fleet/setup-choice.png)

Choose **A new OpsTend**, then create the first administrator account. The same page
decides two system services:

- **Secrets**: by default OpsTend runs OpenBao for the passwords and keys of applications.
  Tick **Use my own OpenBao or Vault instead** only if you already run one
  ([secrets](secrets.md)).
- **Linux directory, DNS and certificates**: **Grethel Labs Directory (FreeIPA)** is
  selected by default. Today it only starts once a deployment was prepared for it
  ([managed directory](managed-directory.md)); until then the system service waits.
  Choose **Continue without FreeIPA** if you do not need it now.

![Creating the first administrator account, with the choices for secrets and the directory](first-fleet/setup-account.png)

After **Create account** the **Operations** page opens and OpsTend sets up the system
services by itself. On the test machine:

| After | What happened |
| --- | --- |
| 1 minute | OpenBao installed and initialised; OpsTend keeps its unseal key in its own store |
| 2 minutes | the vulnerability data service (Advisories) installed and its first load done for Debian; it mirrors what the fleet runs |
| right away | a reboot of the new machine waiting under **Pending decisions**, because the distribution had installed an update; approve it when it suits you |

![The Operations page a few minutes after setup, with the system services being set up](first-fleet/operations-setup.png)

The automation setting **Set up and repair system services** decides whether OpsTend
does this on its own (the default) or waits for your approval. **Applications →
System services** shows what fills each place.

![System services after setup: secrets and vulnerability data run, the directory waits](first-fleet/system-services.png)

## 3. Add a host

**Systems → Add a host**. Three ways:

- **In my network**: OpsTend searches the private networks it knows, or the one you
  enter. If the host is not found, open **The host is not listed** and enter its address.
- **External host**: a server elsewhere, such as a rented VPS. It first gets a WireGuard
  connection to your network; by default it then reaches only OpsTend, nothing else in
  your network.
- **Run a command yourself**: one line to paste on the host, no password in the browser.

Confirm the fingerprint (compare it on the host with `ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`), then sign in once as `root` or as a user with
`sudo`, with a **Password** or a **Private key**. Neither is stored.

![Confirming the identity of the new host](first-fleet/add-host-identity.png)

Adding the Ubuntu 24.04 host took 31 seconds: connect over SSH, check the system, copy
OpsTend, install it and join the cluster, wait until the host reports.

![The host was added](first-fleet/add-host-done.png)

What OpsTend does next by itself: because the fleet now runs Ubuntu, it adds Ubuntu to
the vulnerability data service (a few minutes; up to 1.5 GB to download), and the first
security scan of the host follows.

| Kind of host | How it is added |
| --- | --- |
| Debian, Ubuntu | over SSH; OpsTend installs itself and the host becomes a node |
| AlmaLinux, Rocky, RHEL, Fedora | the same; firewalld gets ports 8443 and 47471 |
| openSUSE, Alpine, Arch | the same; Arch only takes complete upgrades |
| Proxmox VE | the root password once; OpsTend keeps only an API token for `opstend@pve` |
| An external server | **External host**: OpsTend's VPN, your own WireGuard server, or a VPN that is already there |

Details: [operations](operations.md).

## 4. Turn on Zorec

Zorec answers with rules until it has a model. **Settings → Inference** gives it one in a
single step:

1. Choose the **Host**. OpsTend lists the models that fit it, each **on the GPU** or
   **on the CPU**, with about how fast it writes, the context it gets, the download and
   the memory it reserves. The models that do not fit are listed below, each with the
   reason.
2. Choose the model and press **Prepare**. The preview shows one job: install the engine
   for the model, wait for its download, install the AI gateway beside it, and let Zorec
   use the model after one real answer. **Approve and run** starts it.

![Choosing a model under Settings, Inference](first-fleet/inference.png)

On the test machine, without a GPU and with about 4 GB of free memory, only the small
test model fitted: Qwen3 0.6B on the CPU, with 16,384 tokens of context and 2387 MB
reserved. It is enough to try Zorec, not for work. Details and model sizes:
[Zorec's model](model-service.md).

Then, under **Settings → Zorec & AI**:

- **Use AI** turns the model on.
- **Permissions** say what Zorec may do. **Prepare changes** turns its answers into jobs
  that you approve; **Act on its own** lets it start jobs where the automation allows.
- **Commands** say what Zorec runs on hosts without asking: **Ask every time**,
  **Read-only on its own** or **Everything on its own**, separately for consoles and for
  the chat.
- The **Automation kill switch** under **Settings → Automation** stops every automatic
  change, also Zorec's, at once.

## 5. The first day

The sheet **Your fleet on one sheet** shows these steps until each is done; after signing in
you land there, and the **Operations** page links to it. **Do not offer at the start again**
makes **Operations** your start page; the sheet stays in the navigation under Help. A step
that fails says why.

![The first steps on the sheet](first-fleet/first-steps.png)

| Step | Where | Done when |
| --- | --- | --- |
| Add your other hosts | **Systems → Add a host** | the fleet has more than one host |
| Save OpsTend's own backup | **Settings → OpsTend backup** | a recovery kit exists and a current copy is on a node |
| Copy backups outside the fleet | **Settings → Storage** | a copy really reached the storage outside |
| Get notified when OpsTend needs you | **Settings → Notifications** | a channel works, or a browser receives notifications |
| Check the maintenance window | **Settings → Automation** | you saved the automation settings once |
| Choose how much OpsTend does on its own | **Settings → Automation** | you chose **Careful**, **Balanced** or **Full automation**, or saved the settings |
| Test a restore | the backups of an application | a restore test passed |
| Give Zorec a model | **Settings → Inference** | Zorec answers with a model |

The maintenance window is when reboots and updates start, except for known exploited
flaws. The default is Sunday from 02:00 for three hours, in the time zone
`Europe/Berlin`: set your own. See
[backups](backups.md) and [disaster recovery](disaster-recovery.md).

## 6. When something fails

The five failures seen most often on a first installation, with what to do:

| You see | Cause | What to do |
| --- | --- | --- |
| `401 Unauthorized` from `enterprise.proxmox.com` | Proxmox VE without a subscription uses the enterprise repositories | turn on `pve-no-subscription` (see [What you need](#what-you-need)), then retry the job |
| "needs 8 GB there at its peak" for the vulnerability data service | less than 8 GB free under `/var/lib` | free space, give the disk more, or let OpsTend choose another host; leaving out Ubuntu needs much less |
| "OpenBao cannot be reached" or "OpenBao is sealed" | OpenBao is not up yet, or restarted sealed | **Applications → System services** shows its state; OpsTend repairs it as a system service. `sudo journalctl -u opstend` on the controller says why |
| "no model yet" when Zorec connects | only a gateway was installed (under Other ways), without an engine or provider | choose a model under **Settings → Inference**, which installs the engine and the gateway together, or add a provider to the gateway |
| Mirroring Ubuntu fails with "Not stable" | the vulnerability data service ran out of room or memory during the larger load | give its host more disk under `/var/lib` and memory (2 GB), then retry |

Ask Zorec about any failed job: it reads the job and its steps. With **Run commands from
the chat** it can also look at logs, after your confirmation.
