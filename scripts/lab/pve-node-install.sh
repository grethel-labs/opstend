#!/bin/sh
# Turn a fresh Debian 13 lab VM into a Proxmox VE node (no-subscription repository).
# Run as root on the VM, twice: the first run installs the Proxmox kernel and asks
# for a reboot, the second installs Proxmox VE. For disposable test labs only.
#   sh pve-node-install.sh <ip address>
set -eu
IP="${1:?usage: pve-node-install.sh <ip>}"
NAME="$(hostname -s)"
export DEBIAN_FRONTEND=noninteractive
KEYRING=/usr/share/keyrings/proxmox-archive-keyring.gpg

# Cloud images do not tell grub-pc where it lives; answer that before any upgrade.
DISK="$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" | head -n1)"
echo "grub-pc grub-pc/install_devices multiselect /dev/${DISK:-sda}" | debconf-set-selections
dpkg --configure -a >/dev/null

# The node name must resolve to the LAN address, and cloud-init must keep it so.
echo 'manage_etc_hosts: false' > /etc/cloud/cloud.cfg.d/99-opstend-hosts.cfg
sed -i "/[[:space:]]$NAME\([[:space:]]\|$\)/d" /etc/hosts
echo "$IP $NAME.lab.internal $NAME" >> /etc/hosts
# The VM's user data wins over cloud.cfg.d, so also fix the template cloud-init renders.
TMPL=/etc/cloud/templates/hosts.debian.tmpl
[ -f "$TMPL" ] && sed -i "s/^127\.0\.1\.1 .*/$IP $NAME.lab.internal $NAME/" "$TMPL"

if ! uname -r | grep -q pve; then
  [ -f "$KEYRING" ] || curl -fsSL -o "$KEYRING" https://enterprise.proxmox.com/debian/proxmox-archive-keyring-trixie.gpg
  cat > /etc/apt/sources.list.d/pve-install-repo.sources <<SRC
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: $KEYRING
SRC
  apt-get update -q
  apt-get -y -q full-upgrade
  apt-get -y -q install proxmox-default-kernel
  echo "REBOOT"
  exit 0
fi

echo "postfix postfix/main_mailer_type select Local only" | debconf-set-selections
echo "postfix postfix/mailname string $NAME.lab.internal" | debconf-set-selections
apt-get update -q
apt-get -y -q install proxmox-ve postfix open-iscsi chrony
# The package adds the enterprise repository, which needs a subscription.
rm -f /etc/apt/sources.list.d/pve-enterprise.sources /etc/apt/sources.list.d/ceph.sources
apt-get -y -q remove os-prober 'linux-image-*cloud*' linux-image-amd64 >/dev/null 2>&1 || true
update-grub >/dev/null 2>&1 || true
systemctl is-active pveproxy pvedaemon pve-cluster
pveversion
