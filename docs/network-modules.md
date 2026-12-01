# Network modules

OpsTend reads networks through **modules** that share one interface: each gives its
devices with ports, networks (VLANs and subnets), clients and firewall rules in the same
form, and says which changes it can make. The network pages, insights and Zorec work the
same with every module.

| Module | Reads | Changes |
| --- | --- | --- |
| **Linux router** | interfaces with addresses and VLAN ids (`ip`), clients from dnsmasq's leases, OpsTend's own rules | block traffic from one network to another, allow it again |
| **UniFi** | devices with ports, LLDP and PoE, networks, clients, firewall rules | none yet: changes need tests on real UniFi hardware; the pages say how to do them in the UniFi app |

## A Linux machine as router

Any Linux machine OpsTend manages (with its agent) can be a router: open it under
**Systems** and tick **This machine routes between networks**. Its networks appear under
**Network → Networks and firewall**, its DHCP clients under **Clients**.

**Block traffic between networks** prepares a job. The rule goes into a table of its
own, `inet opstend_router`, so a firewall you run yourself stays as it is; the whole
table is replaced in one step, and the job can be rolled back. A block stops connections
that start in the first network; answers to connections that start in the other one
still pass. The rules are kept in `/etc/opstend/router.json` and come back at boot.

Changes go through the fixed root command `opstend router-apply`, which takes only
interface names; the agent allows nothing else on the router (see the
[threat model](threat-model.md)).

## Not yet

OpenWrt, OPNsense and MikroTik, SNMP and LLDP of other switches, and UniFi's official
Network API: OpsTend reads UniFi through the controller's own API, which the official
one does not yet cover (see [interfaces](reference/interfaces.md)).
