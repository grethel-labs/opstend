#!/bin/sh
# The contract tests of the runtimes (tests/runtime_contract) against the real thing.
#
#   sh scripts/lab/runtime-contract.sh debian     # Podman, and a virtual machine with libvirt
#   sh scripts/lab/runtime-contract.sh proxmox    # a container and a virtual machine of Proxmox VE
#
# Run it ON a throwaway virtual machine, from a checkout, as a user with sudo without a
# password; `uv` must be there. It installs packages, changes the network and the firewall
# and leaves them so: delete the machine afterwards. It refuses a machine that has OpsTend
# or guests on it. scripts/lab/proxmox-lab.sh makes such machines (8 GB for `proxmox`,
# 6 GB for `debian`), scripts/lab/pve-node-install.sh turns one into a Proxmox VE server.
#
# RUNTIMES picks some of them, e.g. RUNTIMES=libvirt-vm. Further arguments go to pytest.
# Not shown by it: a new virtual machine joining the fleet (tests/runtime_contract/contract_real.py).
set -eu
KIND="${1:-}"
case "$KIND" in debian | proxmox) shift ;; *) echo "usage: $0 debian|proxmox [pytest arguments]"; exit 2 ;; esac
cd "$(dirname "$0")/../.."
NET=10.77.0  # the guests' own network inside this machine

say() { printf 'runtime contract: %s\n' "$*"; }
die() { say "$*" >&2; exit 1; }
systemd-detect-virt -q --vm || die "this is not a virtual machine; run it on a throwaway one"
[ ! -e /etc/opstend ] || die "OpsTend is installed on this machine; run it on a throwaway one"
sudo -n true || die "sudo asks for a password"
command -v uv >/dev/null || die "uv is not installed"

packages() {
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -q >/dev/null
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "$@" >/dev/null
}

debian() {
  RUNTIMES="${RUNTIMES:-podman libvirt-vm}"
  packages podman nftables curl
  case " $RUNTIMES " in *" libvirt-vm "*) ;; *) return 0 ;; esac
  [ -e /dev/kvm ] || die "this machine has no KVM (nested virtualisation is off)"
  packages qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients genisoimage dnsmasq-base
  [ -z "$(sudo virsh list --all --name)" ] || die "there are virtual machines here"
  sudo virsh net-info default | grep -q 'Active:.*yes' || sudo virsh net-start default
}

proxmox() {
  RUNTIMES="${RUNTIMES:-proxmox-lxc proxmox-vm}"
  command -v pveversion >/dev/null || die "this is not a Proxmox VE server"
  [ -z "$(sudo qm list; sudo pct list)" ] || die "there are guests here"
  packages skopeo gcc libc6-dev nftables curl
  # A network of the guests' own, with a way out: no address of the network around is taken.
  sudo tee /etc/network/interfaces.d/contract >/dev/null <<IF
auto vmbr77
iface vmbr77 inet static
    address $NET.1/24
    bridge-ports none
    bridge-stp off
    bridge-fd 0
IF
  # A server that was installed a moment ago may still be setting up its network.
  tries=0
  until ip link show vmbr77 >/dev/null 2>&1 || sudo ifup vmbr77; do
    tries=$((tries + 1)); [ "$tries" -lt 60 ] || die "the bridge vmbr77 does not come up"
    sleep 2
  done
  sudo sysctl -q -w net.ipv4.ip_forward=1
  sudo nft -f - <<NFT
table ip contract
delete table ip contract
table ip contract {
  chain postrouting {
    type nat hook postrouting priority 100;
    ip saddr $NET.0/24 oifname != "vmbr77" masquerade
  }
}
NFT
  sudo pvesm set local --content images,rootdir,vztmpl,snippets,backup,iso
  # What closes a container. SSH and the web interface stay open to the network around.
  sudo pvesh set /cluster/firewall/options --enable 1
  OPSTEND_CONTRACT_LXC="$(cat <<JSON
{"net": {"bridge": "vmbr77", "prefix": 24, "gateway": "$NET.1", "first": "$NET.100",
 "last": "$NET.120", "nameservers": ["9.9.9.9"]},
 "storage": "local", "template_storage": "local", "host_address": "$NET.1"}
JSON
)"
  OPSTEND_CONTRACT_VM="$(cat <<JSON
{"bridge": "vmbr77", "storage": "local", "address": "$NET.50/24", "gateway": "$NET.1",
 "nameservers": ["9.9.9.9"]}
JSON
)"
  export OPSTEND_CONTRACT_LXC OPSTEND_CONTRACT_VM
}

"$KIND"
uv sync --locked -q
WHEELS="$(mktemp -d)"
uv build -q --wheel -o "$WHEELS"
OPSTEND_CONTRACT_WHEEL="$(ls "$WHEELS"/opstend-*.whl)"
OPSTEND_CONTRACT="$(echo "$RUNTIMES" | tr ' ' ',')"
export OPSTEND_CONTRACT_WHEEL OPSTEND_CONTRACT
say "trying $RUNTIMES"
uv run pytest -m entry -n 0 tests/runtime_contract -v -rxXs --durations=10 "$@"
