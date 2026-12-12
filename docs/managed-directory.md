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
host files. Configure a separate read-only FreeIPA account through `username` and
`password_file` if you want OpsTend to report inventory counts.

Reload OpsTend's configuration by restarting its service. A fleet that selected Directory
gets a proposed setup job when the controller has the configuration above. For an existing
fleet, open **Applications → System services → Set up Grethel Labs Directory** on that
controller. Review the endpoint, realm and node and approve the job. OpsTend starts the
fixed unit, verifies the private HTTPS connection and reports Directory under
**Run by OpsTend**. The first bootstrap and CA handoff are host preparation steps.

To change providers, use **Connect external FreeIPA** and provide its independently
verified CA. The original managed realm remains on its host. Clients and identities
continue to belong to the realm in which they were enrolled.
