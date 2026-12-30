#!/bin/sh
# The contract tests of the runtimes (tests/runtime_contract) against the real thing.
#
#   sh scripts/lab/runtime-contract.sh debian     # Podman, and a virtual machine with libvirt
#   sh scripts/lab/runtime-contract.sh fedora     # Podman, with SELinux enforcing
#   sh scripts/lab/runtime-contract.sh proxmox    # a container and a virtual machine of Proxmox VE
#
# Run it ON a throwaway virtual machine, from a checkout, as a user with sudo without a
# password; `uv` must be there. It installs packages, changes the network and the firewall
# and leaves them so: delete the machine afterwards. It refuses a machine that has OpsTend
# or guests on it. scripts/lab/proxmox-lab.sh makes such machines (8 GB for `proxmox`,
# 6 GB for the others; `fedora` from its cloud image, LAB_IMG_URL), scripts/lab/pve-node-install.sh turns one into a Proxmox VE server.
#
# RUNTIMES picks some of them, e.g. RUNTIMES=libvirt-vm. IMAGE_STORE is a folder that may
# hold the images already (scripts/ci/test-registry.sh fills it). Further arguments go to pytest.
# Not shown by it: a new virtual machine joining the fleet (tests/runtime_contract/contract_real.py).
set -eu
KIND="${1:-}"
case "$KIND" in debian | fedora | proxmox) shift ;; *) echo "usage: $0 debian|fedora|proxmox [pytest arguments]"; exit 2 ;; esac
cd "$(dirname "$0")/../.."
NET=10.77.0  # the guests' own network inside this machine

say() { printf 'runtime contract: %s\n' "$*"; }
die() { say "$*" >&2; exit 1; }
systemd-detect-virt -q --vm || die "this is not a virtual machine; run it on a throwaway one"
[ ! -e /opt/opstend/current ] || die "OpsTend is installed on this machine; run it on a throwaway one"
sudo -n true || die "sudo asks for a password"
command -v uv >/dev/null || die "uv is not installed"

packages() {
  if [ "$KIND" = fedora ]; then
    sudo dnf install -y -q --setopt=install_weak_deps=False "$@" >/dev/null
    return
  fi
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -q >/dev/null
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "$@" >/dev/null
}

# The images from a registry on this machine, as in CI: every case fetches its image anew,
# and Docker Hub stops answering an address that asks so often. $1: where it listens.
registry() {
  REGISTRY="$1:5001"
  if [ "$KIND" = fedora ]; then service=docker-distribution; program=registry; else service=docker-registry; program=$service; fi
  packages skopeo "$service"
  sudo systemctl disable -q --now "$service" 2>/dev/null || true
  store="$(mktemp -d)"
  grep -E '/(haproxy|curl):' scripts/ci/images.txt >"$store/images.txt"
  IMAGES="$store/images.txt" MAIN_IMAGES="$store/images.txt" TEST_REGISTRY_ADDRESS="$REGISTRY" \
    scripts/ci/test-registry.sh "$(command -v "$program")" "${IMAGE_STORE:-$store/data}"
  export OPSTEND_CONTRACT_REGISTRY="$REGISTRY"  # for the virtual machines made here
}

debian() {
  RUNTIMES="${RUNTIMES:-podman libvirt-vm}"
  packages podman nftables curl
  case " $RUNTIMES " in *" libvirt-vm "*) ;; *) registry 127.0.0.1; return 0 ;; esac
  [ -e /dev/kvm ] || die "this machine has no KVM (nested virtualisation is off)"
  packages qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients genisoimage dnsmasq-base
  [ -z "$(sudo virsh list --all --name)" ] || die "there are virtual machines here"
  sudo virsh net-info default | grep -q 'Active:.*yes' || sudo virsh net-start default
  registry "$(ip -4 -o addr show virbr0 | awk '{sub("/.*", "", $4); print $4}')"
}

fedora() {
  RUNTIMES="${RUNTIMES:-podman}"
  [ "$(getenforce)" = Enforcing ] || die "SELinux does not enforce its rules here"
  packages podman nftables curl
  registry 127.0.0.1
}

proxmox() {
  RUNTIMES="${RUNTIMES:-proxmox-lxc proxmox-vm}"
  command -v pveversion >/dev/null || die "this is not a Proxmox VE server"
  [ -z "$(sudo qm list; sudo pct list)" ] || die "there are guests here"
  packages gcc libc6-dev nftables curl
  # A network of the guests' own, with a way out: no address of the network around is taken.
  if ! ip link show vmbr77 >/dev/null 2>&1; then
    sudo ip link add vmbr77 type bridge
    sudo ip addr add "$NET.1/24" dev vmbr77
    sudo ip link set vmbr77 up
  fi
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
  sudo pvesh create /cluster/firewall/rules --type in --action ACCEPT --enable 1 \
    --iface vmbr77 --proto tcp --dport 5001 --comment "the registry of the tests"
  sudo pvesh set /cluster/firewall/options --enable 1
  registry "$NET.1"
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
uv run pytest -m entry -n 0 tests/runtime_contract -rxX --durations=10 "$@"
if [ "$KIND" = fedora ]; then
  denied="$(sudo ausearch --input-logs -m avc -ts boot 2>/dev/null | grep denied || true)"
  [ -z "$denied" ] || die "SELinux denied something:
$denied"
fi
