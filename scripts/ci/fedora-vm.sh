#!/bin/sh
# The contract tests of the runtimes with Podman on Fedora, where SELinux enforces its rules:
# in a virtual machine of its own (QEMU with KVM), made from Fedora's cloud image and gone
# with this script. Runs on an Ubuntu runner with the checkout as its folder; needs sudo.
# IMAGE_STORE: as for scripts/lab/runtime-contract.sh, which does the work inside.
set -eu
cd "$(dirname "$0")/../.."
URL=https://download.fedoraproject.org/pub/fedora/linux/releases/43/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-43-1.6.x86_64.qcow2
SHA256=846574c8a97cd2d8dc1f231062d73107cc85cbbbda56335e264a46e3a6c8ab2f  # its CHECKSUM file
work="$(mktemp -d)"
trap '[ ! -f "$work/pid" ] || sudo kill "$(sudo cat "$work/pid")" 2>/dev/null; sudo rm -rf "$work"' EXIT

scripts/ci/retry.sh 180 3 sudo apt-get update -q
scripts/ci/retry.sh 180 3 sudo apt-get install -y -q --no-install-recommends qemu-system-x86 qemu-utils genisoimage rsync
scripts/ci/retry.sh 300 3 curl -fsSL -o "$work/disk.qcow2" "$URL"
echo "$SHA256  $work/disk.qcow2" | sha256sum --check -
qemu-img resize -q "$work/disk.qcow2" 20G

ssh-keygen -q -t ed25519 -N '' -f "$work/key"
printf 'instance-id: fedora\nlocal-hostname: fedora\n' >"$work/meta-data"
cat >"$work/user-data" <<USER
#cloud-config
users:
  - name: tester
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys: ["$(cat "$work/key.pub")"]
USER
genisoimage -quiet -output "$work/seed.iso" -volid cidata -joliet -rock "$work/user-data" "$work/meta-data"
sudo qemu-system-x86_64 -machine q35,accel=kvm -cpu host -smp 4 -m 6144 -display none -daemonize \
  -pidfile "$work/pid" -serial "file:$work/console" \
  -drive "file=$work/disk.qcow2,if=virtio" -drive "file=$work/seed.iso,media=cdrom,readonly=on" \
  -nic user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:2222-:22

login="ssh -i $work/key -p 2222 -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=$work/known -o ConnectTimeout=5"
inside() { $login tester@127.0.0.1 "$@"; }
tries=0
until inside true 2>/dev/null; do
  tries=$((tries + 1))
  [ "$tries" -lt 60 ] || { echo "::error::Fedora did not start"; sudo tail -n 50 "$work/console"; exit 1; }
  sleep 3
done
inside 'cloud-init status --wait >/dev/null || true; command -v rsync >/dev/null || sudo dnf install -y -q rsync; mkdir -p opstend images'
rsync -a --exclude .venv --exclude node_modules --exclude .git -e "$login" ./ tester@127.0.0.1:opstend/
[ ! -d "${IMAGE_STORE:-}" ] || rsync -a -e "$login" "$IMAGE_STORE/" tester@127.0.0.1:images/
rsync -a -e "$login" "$(command -v uv)" tester@127.0.0.1:
inside 'sudo install -m755 uv /usr/local/bin/uv && cd opstend && IMAGE_STORE="$HOME/images" sh scripts/lab/runtime-contract.sh fedora'
