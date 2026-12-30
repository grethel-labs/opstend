#!/bin/sh
# Disposable OpsTend test lab on one Proxmox VE host.
#
#   sudo sh scripts/lab/proxmox-lab.sh up        # bridge, NAT, 3 Debian 13 VMs
#   sudo sh scripts/lab/proxmox-lab.sh down      # remove VMs, bridge and NAT
#   sudo sh scripts/lab/proxmox-lab.sh status
#   sudo sh scripts/lab/proxmox-lab.sh vms       # only the VMs, where the bridge is there already
#   sudo sh scripts/lab/proxmox-lab.sh vms-down  # remove only them (others use the bridge too)
#
# The lab gets its own bridge with NAT to the internet. Lab VMs cannot reach the
# host's LAN (private ranges are dropped), so experiments stay contained.
# Nested Proxmox VE nodes for HA tests (needs nested virtualisation), then run
# scripts/lab/pve-node-install.sh on each:
#   sudo LAB_VMID=9411 LAB_NAME=pve-lab LAB_IP=21 sh scripts/lab/proxmox-lab.sh up
#
#   sudo LAB_KEY=... sh scripts/lab/proxmox-lab.sh external   # one "external" server in its
#       own network: from there only UDP 51820 into the lab (like a router port forward);
#       from the lab only SSH and UDP 51820 to it.
#
# Another distribution: its official cloud image and the checksum its makers publish
# (SHA-256 or SHA-512), e.g. LAB_IMG_URL=https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
#   LAB_IMG_SHA=<from SHA256SUMS next to it>
#
# LAB_UPGRADE=0 keeps the packages as in the image (cloud-init upgrades them at first
# boot otherwise), so that there are updates to test with.
#
# Settings via environment: LAB_NAME (opstend-lab), LAB_IP (11, first host part),
# LAB_VMID (9401), LAB_COUNT (3), LAB_BRIDGE (vmbr9400),
# LAB_NET (10.94.0), LAB_UPLINK (vmbr0), LAB_STORAGE (local-lvm), LAB_MEM (6144),
# LAB_CORES (4), LAB_DISK (32G), LAB_KEY (~/.ssh/opstend-lab.pub of the caller).
set -eu
NAME="${LAB_NAME:-opstend-lab}"
FIRST_IP="${LAB_IP:-11}"
VMID="${LAB_VMID:-9401}"
COUNT="${LAB_COUNT:-3}"
BRIDGE="${LAB_BRIDGE:-vmbr9400}"
NET="${LAB_NET:-10.94.0}"
UPLINK="${LAB_UPLINK:-vmbr0}"
STORAGE="${LAB_STORAGE:-local-lvm}"
MEM="${LAB_MEM:-6144}"
CORES="${LAB_CORES:-4}"
DISK="${LAB_DISK:-32G}"
KEY="${LAB_KEY:-}"
EXT_BRIDGE="${LAB_EXT_BRIDGE:-vmbr9500}"
EXT_NET="${LAB_EXT_NET:-10.95.0}"
IMG_DIR=/var/lib/vz/template/opstend-lab
IMG_URL="${LAB_IMG_URL:-https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2}"
IMG_SHA="${LAB_IMG_SHA:-}"
IMG="$IMG_DIR/$(basename "$IMG_URL" | sed 's/\.img$/.qcow2/')"

say() { printf 'lab: %s\n' "$*"; }
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
command -v qm >/dev/null || { echo "this is not a Proxmox VE host"; exit 1; }

bridge_up() {
  if [ ! -f "/etc/network/interfaces.d/opstend-lab" ]; then
    cat > /etc/network/interfaces.d/opstend-lab <<IF
auto $BRIDGE
iface $BRIDGE inet static
    address $NET.1/24
    bridge-ports none
    bridge-stp off
    bridge-fd 0
IF
  fi
  ip link show "$BRIDGE" >/dev/null 2>&1 || ifup "$BRIDGE"
  sysctl -q -w net.ipv4.ip_forward=1
  nft -f - <<NFT
table inet opstend_lab
delete table inet opstend_lab
table inet opstend_lab {
  chain forward {
    type filter hook forward priority -10; policy accept;
    ct state established,related accept
    iifname "$BRIDGE" ip daddr $NET.0/24 accept
    # Outbound like a home router: any UDP (WireGuard peers use random ports) and SSH.
    iifname "$BRIDGE" oifname "$EXT_BRIDGE" meta l4proto udp accept
    iifname "$BRIDGE" oifname "$EXT_BRIDGE" tcp dport 22 accept
    iifname "$EXT_BRIDGE" oifname "$BRIDGE" udp dport 51820 accept
    iifname "$BRIDGE" ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 } drop
    iifname "$EXT_BRIDGE" ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 } drop
    iifname "$BRIDGE" oifname "$UPLINK" accept
    iifname "$EXT_BRIDGE" oifname "$UPLINK" accept
    oifname "$BRIDGE" ct state established,related accept
  }
  chain postrouting {
    type nat hook postrouting priority 100;
    ip saddr { $NET.0/24, $EXT_NET.0/24 } oifname "$UPLINK" masquerade
    # Like a home router: the external server sees the lab only as its gateway.
    ip saddr $NET.0/24 oifname "$EXT_BRIDGE" masquerade
  }
}
NFT
  say "bridge $BRIDGE ($NET.0/24) with NAT via $UPLINK"
}

image() {
  mkdir -p "$IMG_DIR"
  [ -f "$IMG" ] || { curl -fsSL -o "$IMG.part" "$IMG_URL" && mv "$IMG.part" "$IMG"; }
  [ -n "$IMG_SHA" ] || return 0
  case "${#IMG_SHA}" in 64) sum=sha256sum ;; 128) sum=sha512sum ;; *) echo "LAB_IMG_SHA is no SHA-256 or SHA-512"; exit 1 ;; esac
  [ "$($sum < "$IMG" | cut -d' ' -f1)" = "$IMG_SHA" ] || { rm -f "$IMG"; echo "the image does not match its checksum; removed it"; exit 1; }
  say "image matches its published checksum"
}

ext_bridge_up() {
  if [ ! -f "/etc/network/interfaces.d/opstend-lab-ext" ]; then
    cat > /etc/network/interfaces.d/opstend-lab-ext <<IF
auto $EXT_BRIDGE
iface $EXT_BRIDGE inet static
    address $EXT_NET.1/24
    bridge-ports none
    bridge-stp off
    bridge-fd 0
IF
  fi
  ip link show "$EXT_BRIDGE" >/dev/null 2>&1 || ifup "$EXT_BRIDGE"
}

vm_up() {
  i=0
  while [ "$i" -lt "$COUNT" ]; do
    id=$((VMID + i)); n=$((i + 1)); ip="$NET.$((FIRST_IP + i))"
    if qm status "$id" >/dev/null 2>&1; then i=$((i + 1)); continue; fi
    qm create "$id" --name "$NAME-$n" --memory "$MEM" --cores "$CORES" --cpu host \
      --machine q35 --scsihw virtio-scsi-single --net0 "virtio,bridge=$BRIDGE" \
      --serial0 socket --vga serial0 --agent enabled=1 --ostype l26 \
      --tags opstend-lab --description "OpsTend test lab node $n (disposable)"
    qm set "$id" --scsi0 "$STORAGE:0,import-from=$IMG,discard=on,ssd=1" >/dev/null
    qm resize "$id" scsi0 "$DISK" >/dev/null
    qm set "$id" --ide2 "$STORAGE:cloudinit" --boot order=scsi0 \
      --ipconfig0 "ip=$ip/24,gw=$NET.1" --nameserver 9.9.9.9 --ciuser opstend \
      --sshkeys "$KEY" >/dev/null
    [ "${LAB_UPGRADE:-1}" = 1 ] || qm set "$id" --ciupgrade 0 >/dev/null
    qm start "$id"
    say "started $NAME-$n ($id) at $ip"
    i=$((i + 1))
  done
}

vm_down() {
  i=0
  while [ "$i" -lt "$COUNT" ]; do
    id=$((VMID + i))
    if qm status "$id" >/dev/null 2>&1; then qm stop "$id" >/dev/null 2>&1 || true; qm destroy "$id" --purge >/dev/null; say "removed $id"; fi
    i=$((i + 1))
  done
}

down() {
  vm_down
  ifdown "$EXT_BRIDGE" 2>/dev/null || true
  rm -f /etc/network/interfaces.d/opstend-lab-ext
  nft delete table inet opstend_lab 2>/dev/null || true
  ifdown "$BRIDGE" 2>/dev/null || true
  rm -f /etc/network/interfaces.d/opstend-lab
}

case "${1:-status}" in
  up | vms)
    [ -n "$KEY" ] && [ -f "$KEY" ] && KEY_FILE="$KEY" || { echo "set LAB_KEY to an SSH public key file"; exit 1; }
    KEY="$KEY_FILE"
    if [ "$1" = up ]; then bridge_up; else ip link show "$BRIDGE" >/dev/null; fi
    image; vm_up ;;
  down) down ;;
  vms-down) vm_down ;;
  external)
    [ -n "$KEY" ] && [ -f "$KEY" ] || { echo "set LAB_KEY to an SSH public key file"; exit 1; }
    ext_bridge_up; bridge_up; image
    BRIDGE="$EXT_BRIDGE" NET="$EXT_NET" NAME=opstend-ext VMID="${LAB_VMID:-9404}" FIRST_IP="${LAB_IP:-14}" COUNT=1 vm_up ;;
  status) qm list | awk 'NR==1 || /opstend-lab/' ;;
  *) echo "usage: $0 up|down|vms|vms-down|external|status"; exit 2 ;;
esac
