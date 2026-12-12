# Grethel Labs Directory as a system service

The first-run wizard selects Grethel Labs Directory by default. Prepare one deployment on
the fleet's controller and a dedicated private host or VM using the
[Directory deployment profiles](https://github.com/grethel-labs/directory/tree/main/deploy).
The Directory runbook covers the private DNS namespace, the client network boundary,
time synchronization, independent administrative access and encrypted off-host recovery.

Get the CA through the Directory console or pinned management SSH. Verify its SHA-256
fingerprint over the certificate in DER form. On the controller, make the CA readable by
the OpsTend service user and add the endpoint to `/etc/opstend/opstend.yaml`:

```yaml
managed_directory:
  hostname: ipa01.ipa.home.arpa
  address: 10.96.0.10
  realm: IPA.HOME.ARPA
  ca_file: /etc/opstend/directory-ca.pem
  ca_sha256: "<verified lowercase hex fingerprint>"
```

Set up the root-owned `opstend-directory.service` systemd unit on that controller.
When started, the unit must start or reconcile the already prepared deployment and return
success only after its DNS, time and authenticated FreeIPA checks pass. Use a fixed
deployment and keep hypervisor, SSH and FreeIPA administrator credentials in protected
host files.

Reload OpsTend's configuration by restarting its service. A fleet that selected Directory
gets a proposed setup job when the controller has the configuration above. For an existing
fleet, open **Applications → System services → Set up Grethel Labs Directory** on that
controller. Review the endpoint, realm and node and approve the job. OpsTend starts the
fixed unit, verifies the private HTTPS connection and reports Directory under
**Run by OpsTend**. The first bootstrap and CA handoff are host preparation steps.

## OpsTend's own account

OpsTend reads and changes the Directory with an account of its own. Under
**Applications → System services → Linux directory, DNS and certificates**, enter a
Directory administrator's name and password once and choose **Make OpsTend's account**.
OpsTend signs in with that login, makes the role `OpsTend` with the privileges *DNS
Administrators*, *Host Administrators*, *Host Enrollment*, *Group Administrators* and
*User Administrators*, makes the user `opstend` and gives it a password only OpsTend
knows. The administrator's login is used for this task only and kept nowhere. The
account's password is sealed with the cluster key like a Proxmox token, so OpsTend can
use it while OpenBao is down. OpsTend replaces it every 30 days by itself. The page then
shows the numbers of people, groups, DNS zones, hosts and certificates.

The account belongs to the Directory it was made in. After switching to another
Directory, make it again there. Making it again in the same Directory gives the account
a new password. A controller configuration with `username` and `password_file` still
takes precedence for reading.

## Nodes elsewhere

A node outside the local network (a VPS, the public entry) reaches only OpsTend through
the site VPN. When a Directory is selected, OpsTend runs the job **Let every node reach
the Directory**: the VPN hub lets those nodes through to the Directory's address on TCP
53, 88, 389, 443, 464 and 636 and UDP 53, 88 and 464, and nothing else, and the nodes
route that one address into the tunnel. The job follows the Directory: a new address
replaces the old one, and turning the Directory off removes it. A node that was down
gets its routes when it is back. The hub must itself reach the Directory's address, and
the Directory must accept requests from the hub's address.

## Switching providers

To change providers, use **Connect external FreeIPA** and provide its independently
verified CA. The original managed realm remains on its host. Clients and identities
continue to belong to the realm in which they were enrolled.
