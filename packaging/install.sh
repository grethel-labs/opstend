#!/bin/sh
# OpsTend installer for any Linux distribution and CPU architecture.
#
#   curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
#   sudo sh install.sh --version 0.3.0 --join opstend1.<fingerprint>.<secret>
#   sudo sh install.sh --apply setup.yaml     # set up (or join) as described in a file
#   sudo sh install.sh --version 0.3.0 --lose-newer-settings   # go back, see below
#
# What it does, in order:
#   1. detects architecture (amd64, arm64, armv7, ppc64le, s390x, riscv64, 386), distribution
#      and init system (systemd or OpenRC),
#   2. downloads the release wheel and SHA256SUMS from GitHub and verifies the checksum;
#      with cosign installed it also verifies the Sigstore signature of SHA256SUMS,
#   3. installs uv and a standalone Python 3.15 into /opt/opstend (nothing system-wide),
#   4. creates the unprivileged user `opstend`, the data and config directories,
#   5. installs and starts the services: `opstend` (web app, API, automation; unprivileged)
#      and `opstend-agent` (root, Unix socket only).
# Re-running the script upgrades in place and keeps the previous release for rollback.
# An earlier version does not keep settings that only a newer one knows. The installer
# names them and goes back only with --lose-newer-settings.
set -eu

REPO="grethel-labs/opstend"
PREFIX="/opt/opstend"
CONF="/etc/opstend"
DATA="/var/lib/opstend"
VERSION="latest"
JOIN="${OPSTEND_JOIN:-}"          # preferred over --join: not visible in the process list
NAME=""
ADDRESS=""
WEB=""                              # where the web app listens; 0.0.0.0:8443 if not given
SITE=""
LABELS=""
DEMO="no"
WHEEL_FILE=""
SERVICE="yes"
APPLY=""
STAGE="no"
CORE=""
GUEST_ADDRESS=""                    # Proxmox: the address of OpsTend's guest, like 192.168.1.50/24
SERVER="ask"                        # Proxmox with OpsTend in a guest: this server joins too
LOSE="no"

say() { printf '\033[1;36mopstend\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mopstend\033[0m %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="$2"; shift 2 ;;
    --join) JOIN="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;               # node name (default: the host name)
    --address) ADDRESS="$2"; shift 2 ;;         # address other nodes use to reach this one
    --web) WEB="$2"; shift 2 ;;                 # ADDRESS:PORT of the web app (new installations)
    --site) SITE="$2"; shift 2 ;;
    --label) LABELS="$LABELS $2"; shift 2 ;;    # key=value, may be repeated
    --demo) DEMO="yes"; shift ;;
    --apply) APPLY="$2"; shift 2 ;;             # a YAML file, see docs/reference/apply.md
    --wheel) WHEEL_FILE="$2"; shift 2 ;;        # install a local wheel (CI, air-gapped)
    --no-service) SERVICE="no"; shift ;;        # install only; do not set up services
    --stage) STAGE="yes"; shift ;;              # set everything up but do not start the services
    --lose-newer-settings) LOSE="yes"; shift ;;
    --core) CORE="$2"; shift 2 ;;               # on Proxmox: guest (own container, default), vm (own VM) or host
    --guest-address) GUEST_ADDRESS="$2"; shift 2 ;;
    --no-server) SERVER="no"; shift ;;          # with a guest of its own: leave this server out
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done

[ "$(id -u)" = "0" ] || die "run as root (sudo sh install.sh)"
# Proxmox VE, installed from its own image, has no sudo: then the hints go without it.
AS_ROOT=""
if command -v sudo >/dev/null 2>&1; then AS_ROOT="sudo "; fi
[ -z "$APPLY" ] || [ -r "$APPLY" ] || die "cannot read $APPLY"

case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64; UVARCH=x86_64 ;;
  aarch64|arm64) ARCH=arm64; UVARCH=aarch64 ;;
  armv7l|armv7) ARCH=armv7; UVARCH=armv7 ;;
  ppc64le) ARCH=ppc64le; UVARCH=powerpc64le ;;
  s390x) ARCH=s390x; UVARCH=s390x ;;
  riscv64) ARCH=riscv64; UVARCH=riscv64gc ;;
  i686|i386) ARCH=386; UVARCH=i686 ;;
  *) die "architecture $(uname -m) is not supported" ;;
esac
# A 32-bit userland on a 64-bit kernel (containers, emulation) reports the kernel's machine.
if [ "$(getconf LONG_BIT 2>/dev/null)" = "32" ]; then
  case "$ARCH" in amd64) ARCH=386; UVARCH=i686 ;; arm64) ARCH=armv7; UVARCH=armv7 ;; esac
fi

LIBC=gnu
ldd --version 2>&1 | grep -qi musl && LIBC=musl
for f in /lib/ld-musl-*; do [ -e "$f" ] && LIBC=musl; done
[ "$ARCH" = "armv7" ] && UVTRIPLE="armv7-unknown-linux-${LIBC}eabihf" || UVTRIPLE="${UVARCH}-unknown-linux-${LIBC}"

[ -r /etc/os-release ] || die "cannot read /etc/os-release"
# Read in a subshell: os-release defines VERSION and NAME, which would otherwise
# overwrite the installer's own settings ("latest" became "13 (trixie)").
PRETTY_NAME="$(. /etc/os-release && printf '%s' "${PRETTY_NAME:-Linux}")"
if [ -d /run/systemd/system ]; then INIT=systemd; elif command -v rc-service >/dev/null 2>&1; then INIT=openrc; elif [ "$SERVICE" = "no" ]; then INIT=none; else die "neither systemd nor OpenRC found"; fi
say "${PRETTY_NAME:-Linux} · $ARCH ($LIBC) · $INIT"

need() { command -v "$1" >/dev/null 2>&1; }
# Package mirrors fail now and then; try a few times before giving up.
retry() {
  for pause in 5 15 0; do
    "$@" && return 0
    [ "$pause" = 0 ] || { say "that did not work; trying again in ${pause}s"; sleep "$pause"; }
  done
  return 1
}
REFRESHED=no
refresh_packages() {
  # pacman refreshes as it installs below: refreshing alone would leave a partial upgrade.
  if need apt-get; then apt-get -o Acquire::Retries=3 update -q >/dev/null; fi
}
install_packages() {
  # A failed apt refresh can leave the index empty, so refresh again before each attempt.
  if [ "$REFRESHED" = "no" ]; then refresh_packages || return 1; fi
  if need apt-get; then DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y -q "$@" >/dev/null
  elif need dnf; then dnf install -y -q "$@" >/dev/null
  elif need zypper; then zypper -n -q install "$@" >/dev/null
  elif need apk; then apk add -q --no-cache "$@" >/dev/null
  # Arch supports only complete upgrades, so installing a package upgrades the system too.
  elif need pacman; then pacman -Syu --noconfirm --needed "$@" >/dev/null
  else die "no supported package manager to install $*"; fi
}
pkg_install() {
  retry install_packages "$@" || die "could not install: $* (are the package mirrors reachable?)"
  REFRESHED=yes
}
need curl || pkg_install curl
# Downloads fail now and then. A passing failure (no connection, a transfer that broke off,
# 403, 408, 429, 5xx) is tried again; anything else (404) stops at once. Each attempt loads
# into DEST.part and only a complete answer 200 becomes DEST, so a cut-off download never
# counts. With "optional" a failure only says so. Messages show the address without its
# query part.
FETCHED=""
fetch() {
  url="$1"; dest="$2"; shown="${url%%\?*}"
  for pause in 5 15 0; do
    rm -f "$dest.part"
    answer="$(curl -sSL --connect-timeout 20 --speed-limit 1000 --speed-time 60 -o "$dest.part" -w '%{http_code} %{url_effective}' "$url" 2>/dev/null)" && rc=0 || rc=$?
    code="${answer%% *}"; FETCHED="${answer#* }"
    if [ "$rc" = 0 ] && [ "$code" = 200 ]; then mv -f "$dest.part" "$dest"; return 0; fi
    rm -f "$dest.part"
    case "$code" in
      000|""|200|403|408|429|5??) [ "$pause" = 0 ] || { say "download of $shown failed (HTTP ${code:-000}, curl error $rc); trying again in ${pause}s"; sleep "$pause"; } ;;
      *) break ;;
    esac
  done
  case "$code" in
    000|"") why="no connection after 3 attempts (curl error $rc; check DNS, proxy and firewall)" ;;
    200) why="the transfer broke off 3 times (curl error $rc; check the connection and try again)" ;;
    403|429) why="HTTP $code after 3 attempts (GitHub may limit downloads per address; try again in a few minutes)" ;;
    408|5??) why="HTTP $code after 3 attempts (the server has trouble; try again in a few minutes)" ;;
    404) why="HTTP 404, the file is not there (check the version)" ;;
    *) why="HTTP $code" ;;
  esac
  [ "${3:-}" = "optional" ] || die "could not download $shown: $why"
  say "could not download $shown: $why; going on without it"
  return 1
}
# Arch cannot say which updates wait without these (checkupdates and what it needs).
if need pacman && ! { need checkupdates && need fakeroot; }; then pkg_install pacman-contrib fakeroot; fi
need tar || pkg_install tar
need gzip || pkg_install gzip
need sha256sum || pkg_install coreutils

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [ -n "$WHEEL_FILE" ]; then
  WHEEL="$(basename "$WHEEL_FILE")"
  VERSION="$(printf '%s' "$WHEEL" | sed -n 's/^opstend-\([^-]*\)-.*/\1/p')"
  cp "$WHEEL_FILE" "$TMP/$WHEEL"
  say "installing local wheel $WHEEL"
else
  # newest-release: begin
  MAJOR=1  # without --version, only releases of this major version are installed
  if [ "$VERSION" = "latest" ]; then
    # The release page points to the newest release; unlike GitHub's API it has no
    # limit for addresses without an account (60 an hour, shared behind one router).
    fetch "https://github.com/$REPO/releases/latest" "$TMP/latest.html"
    VERSION="$(printf '%s' "$FETCHED" | sed -n 's|.*/tag/v\{0,1\}\([^/]*\)$|\1|p')"
    [ -n "$VERSION" ] || die "could not find the latest release"
    if [ "${VERSION%%.*}" != "$MAJOR" ]; then
      # A later major version is newest: the tags name ours. A tag alone is no release.
      say "OpsTend $VERSION is out; this script installs the newest $MAJOR.x (to take $VERSION, add --version $VERSION)"
      fetch "https://github.com/$REPO.git/info/refs?service=git-upload-pack" "$TMP/refs"
      VERSION=""; tries=0
      for tag in $(sed -n "s|.* refs/tags/v\($MAJOR\.[0-9]*\.[0-9]*\)\$|\1|p" "$TMP/refs" | sort -t. -k2,2nr -k3,3nr); do
        tries=$((tries + 1)); [ "$tries" -le 10 ] || break
        if fetch "https://github.com/$REPO/releases/download/v$tag/SHA256SUMS" "$TMP/probe" optional >/dev/null; then
          VERSION="$tag"; break
        fi
      done
      [ -n "$VERSION" ] || die "could not find a release of OpsTend $MAJOR.x"
    fi
  fi
  # newest-release: end
  BASE="https://github.com/$REPO/releases/download/v$VERSION"
  WHEEL="opstend-$VERSION-py3-none-any.whl"
  say "downloading OpsTend $VERSION"
  fetch "$BASE/$WHEEL" "$TMP/$WHEEL"
  fetch "$BASE/SHA256SUMS" "$TMP/SHA256SUMS"
  fetch "$BASE/SHA256SUMS.sigstore.json" "$TMP/SHA256SUMS.sigstore.json" optional || true
  if need cosign && [ -s "$TMP/SHA256SUMS.sigstore.json" ]; then
    cosign verify-blob --bundle "$TMP/SHA256SUMS.sigstore.json" \
      --certificate-identity "https://github.com/$REPO/.github/workflows/release.yml@refs/heads/main" \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com "$TMP/SHA256SUMS" >/dev/null \
      || die "signature of SHA256SUMS is not valid"
    say "signature verified (Sigstore)"
  fi
  (cd "$TMP" && grep " $WHEEL\$" SHA256SUMS | sha256sum -c - >/dev/null) || die "checksum mismatch for $WHEEL"
  say "checksum verified"
fi

# Going back to an earlier version: what would that version not keep of what is stored here?
# The running OpsTend says so, by name. It stays as it is when it cannot tell, too.
running() {
  if [ "$INIT" = "systemd" ]; then systemctl is-active -q opstend.service
  else rc-service opstend status >/dev/null 2>&1; fi
}
NOW="$(basename "$(readlink "$PREFIX/current" 2>/dev/null || true)")"
# Settings are stored where OpsTend keeps its data; without it, going back loses none.
STORE="$(sed -n 's/^data_dir: *//p' "$CONF/opstend.yaml" 2>/dev/null | head -n1)"
# As YAML reads it: without a comment behind it, quotes around it and blanks at its end.
STORE="$(printf '%s' "$STORE" | sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")"
STORE="${STORE:-$DATA}/state.db"
# 0: not an earlier version. Compared by the shell, so that a broken release can still be
# repaired; a pre-release sorts before its release.
earlier() {
  [ "$1" != "$2" ] || return 1
  key() { case "$1" in *-*) printf '%s\n' "$1" ;; *) printf '%s-zzzz\n' "$1" ;; esac; }
  first="$( { key "$1"; key "$2"; } | sort -V 2>/dev/null | head -n1)" || first=""
  [ -n "$first" ] || return 2
  [ "$first" = "$(key "$1")" ] && return 0
  return 1
}
BACK=1
if [ -n "$NOW" ] && [ -f "$STORE" ]; then earlier "$VERSION" "$NOW" && BACK=0 || BACK=$?; fi
if [ "$BACK" != 1 ]; then
  if [ "$BACK" = 0 ] && running \
     && LOST="$("$PREFIX/current/bin/opstend" newer-settings --than "$VERSION" 2>/dev/null)"; then
    if [ -n "$LOST" ]; then
      say "going back from $NOW to $VERSION: the earlier version would no longer keep this:"
      printf '%s\n' "$LOST" | sed 's/^/    /'
      [ "$LOSE" = "yes" ] || die "nothing was changed. To go back anyway, add --lose-newer-settings"
    fi
  else
    say "going from $NOW to $VERSION: it could not be checked what that version would no longer keep (OpsTend is not running here, or too old to say)"
    [ "$LOSE" = "yes" ] || die "nothing was changed. To go on anyway, add --lose-newer-settings"
  fi
fi

# uv and a standalone Python: identical behaviour on every distribution and architecture.
UV_VERSION=0.13.8
UV_SHA256="74f2f5c6024d397481db228db8fc25eed420db192243f88438c118e7e013e585 uv-aarch64-unknown-linux-gnu.tar.gz
0c6f8593fcf1eadfc60e663b685c408267559d7c5d61c689bbb9f3a7e369ba32 uv-aarch64-unknown-linux-musl.tar.gz
1ddb914171ea853439e5f3f7d2c82f2cccd423d350707e1b6b397d10b53e7ad4 uv-arm-unknown-linux-musleabihf.tar.gz
079618cfa7110f0bf812355cc030d3f309b2ebc085c3c8bcb7c291edf874d57d uv-armv7-unknown-linux-gnueabihf.tar.gz
8378d009ea93bea8131d3bf6316c76bef1bf3c167e1efa0bcf9b32f8c6be92ac uv-armv7-unknown-linux-musleabihf.tar.gz
a02ef14274bdd62f5f8563df42fbaddee622af3673b6779aeb8a838930945130 uv-i686-unknown-linux-gnu.tar.gz
58d36909387012b6dd977ad31290345ad26c54b470c4534509795d2eeaf2234b uv-i686-unknown-linux-musl.tar.gz
4b7857be36535a31dc1e670b79d663bc278f1177e53d3e499e1ed300b72cbd14 uv-powerpc64le-unknown-linux-gnu.tar.gz
ac218efd4ecbc5f08878146003ee5f2c96a837e43e89a973dd5b681d2430e53c uv-riscv64gc-unknown-linux-gnu.tar.gz
4bcdf839b7bf234cca080797c2d86c5c77b34e3c2e065666d08ba8c201c03fa0 uv-riscv64gc-unknown-linux-musl.tar.gz
0b4bb8c6003acb8aca89696d9a10edd310b7336d3f30aa77a59ecfd0b39385af uv-s390x-unknown-linux-gnu.tar.gz
5acfd9177cfecf0bf87578f059728215ccc884388988f55f7a65041b57387d91 uv-x86_64-unknown-linux-gnu.tar.gz
61fb26dabc4f0cf1d050fc6c67d40e43e4fae2994af21ebc1e050b233bf2b5ed uv-x86_64-unknown-linux-musl.tar.gz"
# The unprivileged services execute the release and its interpreter from here.
SAVED_UMASK="$(umask)"
umask 022
mkdir -p "$PREFIX/bin" "$PREFIX/releases" "$PREFIX/python"
chmod 0755 "$PREFIX" "$PREFIX/bin" "$PREFIX/releases"
install -d -m 0700 "$PREFIX/cache"
if [ ! -x "$PREFIX/bin/uv" ]; then
  # A fixed uv, checked against the checksums its makers published for it.
  fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$UVTRIPLE.tar.gz" "$TMP/uv.tar.gz"
  # Plain shell: minimal images (openSUSE Tumbleweed) come without awk.
  want="$(printf '%s\n' "$UV_SHA256" | while read -r sum file; do
    if [ "$file" = "uv-$UVTRIPLE.tar.gz" ]; then echo "$sum"; fi
  done)"
  [ -n "$want" ] || die "no uv for $UVTRIPLE"
  [ "$(sha256sum "$TMP/uv.tar.gz" | cut -d' ' -f1)" = "$want" ] || die "uv does not match its checksum"
  tar -xzf "$TMP/uv.tar.gz" -C "$TMP"
  install -m 0755 "$TMP/uv-$UVTRIPLE/uv" "$PREFIX/bin/uv"
fi
export UV_PYTHON_INSTALL_DIR="$PREFIX/python" UV_CACHE_DIR="$PREFIX/cache"
# A fixed Python (python-build-standalone 20261110). The uv above knows each build of it
# with its SHA-256 and refuses a download that does not match. 3.15 lets OpsTend choose
# the TLS key exchange per connection (opstend.tlsgroups). Keep in step with
# updates/selfupdate.py (PYTHON); older Pythons in $PREFIX/python stay for rollbacks.
PYTHON=3.15.2
SYSTEM_PYTHON=no
if ! retry "$PREFIX/bin/uv" python install -q "$PYTHON"; then
  # Not every platform has a standalone Python (32-bit x86 has none): use the distribution's.
  say "no standalone Python for this platform; using the distribution's"
  need python3 || pkg_install python3
  PYTHON="$(command -v python3)"
  "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 12))' \
    || die "OpsTend needs Python 3.12 or newer; this distribution has $("$PYTHON" -V 2>&1)"
  SYSTEM_PYTHON=yes
fi

case "$ARCH" in amd64|arm64) ;; *)
  # Some dependencies ship no prebuilt wheels for these architectures; build them locally.
  say "installing build tools for $ARCH"
  if need apt-get; then pkg_install build-essential pkg-config libssl-dev libffi-dev cargo
  elif need dnf; then pkg_install gcc pkgconf-pkg-config openssl-devel libffi-devel cargo
  elif need apk; then pkg_install build-base pkgconf openssl-dev libffi-dev cargo
  elif need zypper; then pkg_install gcc pkg-config libopenssl-devel libffi-devel cargo
  elif need pacman; then pkg_install base-devel pkgconf openssl libffi rust; fi
  # Building against the distribution's Python needs its headers.
  if [ "$SYSTEM_PYTHON" = "yes" ]; then
    if need apt-get; then pkg_install python3-dev
    elif need dnf; then pkg_install python3-devel
    elif need apk; then pkg_install python3-dev
    elif need zypper; then pkg_install python3-devel; fi
  fi ;;
esac

REL="$PREFIX/releases/$VERSION"
# A local wheel may be a rebuild of the same version, so it always replaces the files.
if [ ! -x "$REL/bin/opstend" ] || [ -n "$WHEEL_FILE" ]; then
  [ -x "$REL/bin/python" ] || "$PREFIX/bin/uv" venv -q --python "$PYTHON" "$REL"
  EXTRA_INDEX=""
  # piwheels builds for armv7 only for the Pythons of Raspberry Pi OS (3.13 and older so
  # far). For a newer Python, PyPI has armv7 wheels for nearly everything, and the rest
  # (cffi, PyYAML) builds here with the tools above.
  if [ "$ARCH" = "armv7" ] && "$REL/bin/python" -I -c 'import sys; sys.exit(sys.version_info >= (3, 14))'; then
    EXTRA_INDEX="--extra-index-url https://www.piwheels.org/simple"
  elif [ "$ARCH" = "armv7" ]; then
    # This Python was built with clang, and its build flags hold two that GCC does not
    # know on 32-bit ARM (-mno-thumb is GCC's default with -marm; the other only keeps
    # leaf frame pointers). Builds from 20261123 on leave them out. Until then, the
    # compiler call goes without them.
    printf '%s\n' '#!/bin/sh' \
      'for a do shift; case "$a" in -mno-omit-leaf-frame-pointer|-mno-thumb) ;; *) set -- "$@" "$a" ;; esac; done' \
      'exec cc "$@"' > "$TMP/cc"
    chmod 0755 "$TMP/cc"
    export CC="$TMP/cc"
  fi
  # Every dependency at the version this release was tested with (its uv.lock travels in
  # the package); a package that came out an hour ago never reaches a node.
  CONSTRAINTS=""
  if "$REL/bin/python" -I - "$TMP/$WHEEL" "$TMP/locked" <<'PY'
import pathlib, sys, zipfile
wheel, out = sys.argv[1], pathlib.Path(sys.argv[2])
with zipfile.ZipFile(wheel) as z:
    names = set(z.namelist())
    if "opstend/service/locked/uv.lock" not in names:
        sys.exit(1)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("uv.lock", "pyproject.toml"):
        (out / name).write_bytes(z.read(f"opstend/service/locked/{name}"))
PY
  then
    "$PREFIX/bin/uv" export -q --frozen --no-dev --no-emit-project --no-hashes --extra signing \
      --project "$TMP/locked" -o "$TMP/constraints.txt" || die "could not read the versions this release was tested with"
    CONSTRAINTS="-c $TMP/constraints.txt"
  else
    say "this package names no tested versions; taking the newest that fit"
  fi
  # shellcheck disable=SC2086
  if ! VIRTUAL_ENV="$REL" "$PREFIX/bin/uv" pip install -q --reinstall-package opstend $EXTRA_INDEX $CONSTRAINTS "$TMP/${WHEEL}[signing]"; then
    # piwheels builds for armv7 can lag behind: there, versions at least two weeks old.
    if [ "$ARCH" != "armv7" ] || [ -z "$CONSTRAINTS" ]; then die "installing $WHEEL failed"; fi
    say "the tested versions are not all built for armv7 yet; taking ones at least two weeks old"
    # shellcheck disable=SC2086
    VIRTUAL_ENV="$REL" "$PREFIX/bin/uv" pip install -q --reinstall-package opstend $EXTRA_INDEX \
      --exclude-newer "$("$REL/bin/python" -I -c 'import datetime as d; print((d.datetime.now(d.UTC) - d.timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ"))')" "$TMP/${WHEEL}[signing]" || die "installing $WHEEL failed"
  fi
fi
# Keep the package: this node installs hosts you add with exactly the same version.
if [ -f "$TMP/${WHEEL:-}" ]; then
  mkdir -p "$REL/wheel"; rm -f "$REL/wheel"/opstend-*.whl
  install -m 0644 "$TMP/$WHEEL" "$REL/wheel/$WHEEL"
fi
# Repair runtime files created by an earlier installer with a restrictive umask.
chmod -R a+rX "$REL" "$PREFIX/python"
umask "$SAVED_UMASK"
PREV="$(readlink "$PREFIX/current" 2>/dev/null || true)"
ln -sfn "$REL" "$PREFIX/current.new" && mv -T "$PREFIX/current.new" "$PREFIX/current"
# The command `opstend`, always the active release. Some distributions let sudo look
# only into the system folders; there it goes into one of those.
BINDIR=/usr/local/bin
if grep -qs '^Defaults.*secure_path' /etc/sudoers &&
  ! grep -s '^Defaults.*secure_path' /etc/sudoers | grep -q '/usr/local/bin'; then
  BINDIR=/usr/sbin
fi
if [ -L "$BINDIR/opstend" ] || [ ! -e "$BINDIR/opstend" ]; then
  mkdir -p "$BINDIR"
  ln -sfn "$PREFIX/current/bin/opstend" "$BINDIR/opstend"
fi

if [ "$SERVICE" = "no" ]; then
  "$REL/bin/opstend" --version
  say "installed without services: $REL"
  exit 0
fi

# On a Proxmox VE server, a new OpsTend gets a container of its own by default: the
# controller (web app, data, keys) runs there, and only the agent stays on the server.
# `--core host` keeps everything on the server; with no terminal to ask, the default holds.
GUEST="no"
GUESTKIND="container"
if [ -z "$JOIN" ] && [ -z "$APPLY" ] && [ "$STAGE" = "no" ] && [ "$INIT" = "systemd" ] \
   && [ ! -f "$CONF/opstend.yaml" ] && [ -d /etc/pve ] && need pct; then
  case "$CORE" in
    host) ;;
    guest) GUEST="yes" ;;
    vm) need qm || die "--core vm needs a Proxmox VE server with qm"; GUEST="yes"; GUESTKIND="vm" ;;
    "")
      GUEST="yes"
      if [ -r /dev/tty ] && [ -t 2 ]; then
        printf 'Set up OpsTend in its own container on this Proxmox server (recommended)? [Y/n] ' >&2
        ans=""; read -r ans </dev/tty 2>/dev/null || ans=""
        case "$ans" in n|N|no|No) GUEST="no" ;; esac
      fi ;;
    *) die "--core takes guest, vm or host" ;;
  esac
fi

# This server already has a new OpsTend in a guest: then no OpsTend of its own starts here.
CARRIED="no"
CORE_STATE="/var/lib/opstend-core-guest"
for f in "$CORE_STATE"/*.json; do
  [ -f "$f" ] || continue
  grep -q '"mode": *"new"' "$f" && grep -q '"state": *"running"' "$f" && CARRIED="yes"
done
if [ "$CARRIED" = "yes" ] && { [ -n "$JOIN" ] || [ -n "$APPLY" ] || [ "$STAGE" = "yes" ] \
     || [ -e "$DATA/cluster/node.crt" ]; }; then
  CARRIED="member"   # it is or becomes a node the usual way; only the forward is in its way
fi
[ "$CARRIED" != "yes" ] || say "OpsTend already runs in a guest of its own on this server. This run removes a
  forward of this server's ports left from earlier, updates OpsTend in the guest, and adds
  this server to its fleet."

if ! id opstend >/dev/null 2>&1; then
  if need useradd; then useradd --system --user-group --home-dir "$DATA" --shell /usr/sbin/nologin opstend
  else adduser -S -D -H -h "$DATA" -s /sbin/nologin opstend; addgroup -S opstend 2>/dev/null || true; fi
fi
# A user left by an earlier attempt may lack its group (openSUSE made none per user).
if need groupadd && ! getent group opstend >/dev/null 2>&1; then
  groupadd --system opstend && usermod -g opstend opstend
fi
install -d -m 0750 -o opstend -g opstend "$DATA"
install -d -m 0750 -o root -g opstend "$CONF" "$CONF/secrets"
# The address other nodes use: the source address of the default route.
ADDR="$ADDRESS"
[ -n "$ADDR" ] || ADDR="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n1)"
[ -n "$ADDR" ] || ADDR="$(hostname -I 2>/dev/null | cut -d' ' -f1)"
[ -n "$NAME" ] || NAME="$(cat /proc/sys/kernel/hostname)"
case "$NAME$SITE" in *[!A-Za-z0-9._-]*) die "--name and --site may only contain letters, digits, '.', '_' and '-'" ;; esac
LABEL_YAML=""
for pair in $LABELS; do
  key="${pair%%=*}"; value="${pair#*=}"
  case "$key$value" in *[!A-Za-z0-9._-]*) die "invalid --label $pair" ;; esac
  LABEL_YAML="$LABEL_YAML${LABEL_YAML:+, }$key: \"$value\""
done
WROTE_CONF=no
if [ ! -f "$CONF/opstend.yaml" ]; then
  WROTE_CONF=yes
  cat > "$CONF/opstend.yaml" <<YAML
node:
  id: node-$NAME
  name: $NAME
  address: ${ADDR:-127.0.0.1}
  site: ${SITE:-default}
  labels: {$LABEL_YAML}
listen:
  web: ${WEB:-0.0.0.0:8443}
data_dir: $DATA
YAML
  chown root:opstend "$CONF/opstend.yaml"; chmod 0640 "$CONF/opstend.yaml"
fi
# A node installed earlier keeps the port its configuration names.
WEB_PORT="$(sed -n 's/^[[:space:]]*web:[[:space:]]*["'\'']\{0,1\}[^"'\''#]*:\([0-9]\{1,5\}\).*/\1/p' "$CONF/opstend.yaml" | head -n 1)"
WEB_PORT="${WEB_PORT:-8443}"
if [ ! -f "$CONF/tls.key" ]; then
  # Names the host's addresses too, so that programs (not only browsers) accept it.
  "$REL/bin/python" -m opstend.webtls "$CONF" "${ADDR:-}"
fi
chown root:opstend "$CONF/tls.key" "$CONF/tls.crt"
chmod 0640 "$CONF/tls.key" "$CONF/tls.crt"

if [ -n "$JOIN" ]; then
  (umask 077; printf '%s\n' "$JOIN" > "$CONF/secrets/join-token")
  chmod 0600 "$CONF/secrets/join-token"
  chown opstend "$CONF/secrets/join-token"
fi

# firewalld (on by default on openSUSE, Fedora and RHEL relatives) would refuse the web app
# and the cluster port (mutual TLS): the node would join and never be heard of.
if need firewall-cmd && firewall-cmd -q --state 2>/dev/null; then
  if [ "$WEB_PORT" = 8443 ]; then
    firewall-cmd -q --permanent --add-port=8443/tcp --add-port=47471/tcp && firewall-cmd -q --reload
    say "firewalld: opened ports 8443 (web app) and 47471 (cluster)"
  else  # a web app on another port is this machine's own
    firewall-cmd -q --permanent --add-port=47471/tcp && firewall-cmd -q --reload
    say "firewalld: opened port 47471 (cluster)"
  fi
fi

# Service definitions ship inside the package, so offline installs need no download.
SRC="$("$REL/bin/python" -c 'import opstend, pathlib; print(pathlib.Path(opstend.__file__).parent / "service")')"
if [ "$INIT" = "systemd" ]; then
  for unit in opstend.service opstend-agent.service; do
    install -m 0644 "$SRC/systemd/$unit" "/etc/systemd/system/$unit"
  done
  [ "$DEMO" = "yes" ] && sed -i 's|serve --config|serve --demo --config|' /etc/systemd/system/opstend.service
  # Rules before containers at boot. Never restart podman-restart for it: that stops them all.
  install -D -m 0644 "$SRC/systemd/podman-restart.service.d/opstend.conf" \
    /etc/systemd/system/podman-restart.service.d/opstend.conf
  install -m 0644 "$SRC/systemd/opstend-boot-containers.service" \
    /etc/systemd/system/opstend-boot-containers.service
  systemctl daemon-reload
  # Enabled, then started once: a new install starts each unit a single time, an update
  # restarts them on the new release.
  if [ "$GUEST" = "yes" ] || [ "$CARRIED" = "yes" ]; then
    # only the agent here; the controller is in its container
    systemctl enable -q opstend-agent.service
    systemctl restart opstend-agent.service
  else
    systemctl enable -q opstend-agent.service opstend.service
    [ "$STAGE" = "yes" ] || systemctl restart opstend-agent.service opstend.service
  fi
else
  for svc in opstend opstend-agent; do
    install -m 0755 "$SRC/openrc/$svc" "/etc/init.d/$svc"
    rc-update add "$svc" default >/dev/null
    [ "$STAGE" = "yes" ] || rc-service "$svc" restart >/dev/null
  done
fi
if [ "$STAGE" = "yes" ]; then
  say "set up, not started: the services start when the data and settings are in place"
  exit 0
fi

OWN_COMMAND="/opt/opstend/current/bin/opstend"
core_guest() { printf '%s' "$1" | "$PREFIX/current/bin/opstend" core-guest; }
field() { "$REL/bin/python" -I -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"; }

# This server joins the OpsTend in its guest, unless the person says no.
join_server() {
  if [ "$SERVER" = "ask" ]; then
    say "OpsTend also adds this server to its fleet: its agent runs here as root. The store"
    say "for passwords (OpenBao) and applications need it. --no-server leaves the server out."
    if [ -r /dev/tty ] && [ -t 2 ]; then
      printf 'Add this server? [Y/n] ' >&2
      ans=""; read -r ans </dev/tty 2>/dev/null || ans=""
      case "$ans" in n|N|no|No) SERVER="no" ;; esac
    fi
  fi
  if [ "$SERVER" = "no" ]; then
    say "this server was left out. OpsTend works, but it has no place for its password store"
    say "and cannot run applications on this server or make Proxmox guests until you add it"
    say "(run this installer again and answer yes)."
    return 0
  fi
  say "adding this server to the fleet (a minute or two)"
  if JOINED="$(core_guest '{"action":"join-server"}')"; then
    if [ "$(printf '%s' "$JOINED" | field joined)" = "True" ]; then
      say "this server is part of the fleet; OpsTend adds its Proxmox VE by itself."
    else
      say "this server has its code, but OpsTend has not heard from it as part of the fleet yet."
      say "Look under Hosts in a few minutes."
    fi
  else
    say "this server COULD NOT JOIN. The reason is in the line above. OpsTend keeps working;"
    say "run this installer again to try once more."
  fi
}

if [ "$CARRIED" != "no" ]; then
  if ANSWER="$(core_guest '{"action":"repair"}')"; then
    say "no port of this server is forwarded to OpsTend's guest"
    [ "$(printf '%s' "$ANSWER" | field updated)" != "True" ] || say "OpsTend in its guest is updated"
    [ "$CARRIED" != "yes" ] || join_server
    ADDR_OF_GUEST="$(printf '%s' "$ANSWER" | field address)"
    [ "$CARRIED" != "yes" ] || { say "ready. OpsTend is at https://$ADDR_OF_GUEST:8443"; exit 0; }
  else
    say "OpsTend's guest COULD NOT BE BROUGHT UP TO DATE. The reason is in the line above;"
    say "run this installer again once it is gone."
    [ "$CARRIED" != "yes" ] || exit 1
  fi
fi

# The address of the guest is said, and can be changed, before anything is made: it is set
# fixed, so a router that hands it out by DHCP would give it away a second time.
valid_address() {
  "$REL/bin/python" -I -c 'import ipaddress, sys
text = sys.argv[1]
face = ipaddress.IPv4Interface(text)
sys.exit(not ("/" in text and face.ip.is_private and face.network.prefixlen <= 30))' "$1" 2>/dev/null
}

# Why this address cannot be the guest's; nothing when it can.
address_problem() {
  if ! valid_address "$1"; then
    printf '%s' "$1 is not a private address with its prefix; it looks like 192.168.1.50/24"
    return 0
  fi
  core_guest "{\"action\":\"probe\",\"mode\":\"new\",\"kind\":\"$GUESTKIND\",\"address\":\"$1\",\"gateway\":\"$GUEST_GATEWAY\"}" \
    | field address_problem
}

ask_address() {
  FOUND=""; GUEST_GATEWAY=""
  if PROBE="$(core_guest "{\"action\":\"probe\",\"mode\":\"new\",\"kind\":\"$GUESTKIND\"}")"; then
    FOUND="$(printf '%s' "$PROBE" | field proposed_address)"
    GUEST_GATEWAY="$(printf '%s' "$PROBE" | field proposed_gateway)"
  fi
  TYPED="$GUEST_ADDRESS"
  if [ -n "$TYPED" ]; then
    WRONG="$(address_problem "$TYPED")" || WRONG=""
    [ -n "$WRONG" ] || return 0
    say "$WRONG"
  else
    [ -n "$FOUND" ] || return 0   # making it says what is wrong
    say "OpsTend's $GUESTKIND gets the fixed address $FOUND (free now). Pick one your router"
    say "does not hand out by itself; --guest-address sets it without this question."
  fi
  if [ ! -r /dev/tty ] || [ ! -t 2 ]; then
    if [ -z "$TYPED" ]; then GUEST_ADDRESS="$FOUND"; return 0; fi
    # as with a no below: nothing of this run stays, the next one offers the guest again
    [ "$WROTE_CONF" != "yes" ] || rm -f "$CONF/opstend.yaml"
    die "nothing is set up. Give --guest-address another address."
  fi
  while :; do
    printf 'Press Enter to take %s, or type another address (like 192.168.1.50/24): ' "${FOUND:-the proposed one}" >&2
    ans=""; read -r ans </dev/tty 2>/dev/null || ans=""
    [ -n "$ans" ] || { GUEST_ADDRESS="$FOUND"; return 0; }
    WRONG="$(address_problem "$ans")" || WRONG=""
    [ -n "$WRONG" ] || { GUEST_ADDRESS="$ans"; return 0; }
    say "$WRONG"
  done
}

# A guest that could not be made: the server is only taken instead when the person agrees.
instead_on_server() {
  [ -r /dev/tty ] && [ -t 2 ] || return 0   # nobody to ask: as before, on the server
  printf 'Set OpsTend up directly on this server instead? [y/N] ' >&2
  ans=""; read -r ans </dev/tty 2>/dev/null || ans=""
  case "$ans" in y|Y|yes|Yes) return 0 ;; esac
  # nothing of this run's settings stays, so that running it again offers the guest again
  [ "$WROTE_CONF" != "yes" ] || rm -f "$CONF/opstend.yaml"
  return 1
}

if [ "$GUEST" = "yes" ]; then
  ask_address
  say "making OpsTend's own $GUESTKIND (a few minutes)"
  if ANSWER="$(printf '{"action":"create","mode":"new","kind":"%s","site":"%s","address":"%s","gateway":"%s"}' \
      "$GUESTKIND" "${SITE:-default}" "${GUEST_ADDRESS:-auto}" "$GUEST_GATEWAY" \
      | "$PREFIX/current/bin/opstend" core-guest)"; then
    URL="$(printf '%s' "$ANSWER" | field url)"
    say "ready. OpsTend runs in its own $GUESTKIND; the controller is not on this server."
    join_server
    say "Open this link to set it up. OpsTend has an address of its own, the one in the link,"
    say "not the address of this server:"
    printf '\n    %s\n\n' "$URL"
    say "certificate SHA-256:  $(printf '%s' "$ANSWER" | field certificate_sha256)"
    say "compare it with what the browser shows in its warning."
    [ "$GUESTKIND" != "container" ] \
      || say "the setup code again: pct exec $(printf '%s' "$ANSWER" | field vmid) -- $OWN_COMMAND setup-code"
    exit 0
  fi
  say "the $GUESTKIND COULD NOT BE MADE. The reason is in the line above."
  instead_on_server || die "nothing is set up. Run this installer again once the reason is gone."
  say "OpsTend is set up directly on this server instead: its web app, data and keys are"
  say "here, not in a $GUESTKIND of their own. You can move it into one later, once the"
  say "reason is gone; the documentation says how (\"OpsTend in its own container\")."
  GUEST="no"
  systemctl enable -q opstend.service
  systemctl restart opstend.service
fi

ok=no
for _ in 1 2 3 4 5 6 7 8 9 10; do
  # Bounded: a port that drops packets or a service that hangs must not hold this up.
  if SESSION="$(curl -fsk --connect-timeout 3 --max-time 5 https://127.0.0.1:$WEB_PORT/api/session)"; then ok=yes; break; fi
  sleep 2
done
if [ "$ok" != "yes" ]; then
  if [ -n "$PREV" ]; then
    say "new release did not start; switching back to $(basename "$PREV")"
    ln -sfn "$PREV" "$PREFIX/current.new" && mv -T "$PREFIX/current.new" "$PREFIX/current"
    [ "$INIT" = "systemd" ] && systemctl restart opstend.service || rc-service opstend restart
  fi
  # A refused join stops the service before its web app: its own words say why.
  if [ -n "$JOIN" ] && need journalctl; then
    WHY="$(journalctl -u opstend.service -b --no-pager -o cat 2>/dev/null | sed -n 's/^ERROR opstend: //p' | tail -n 1)"
    [ -z "$WHY" ] || die "$WHY"
  fi
  die "OpsTend did not answer on port $WEB_PORT; see the service log (not set up yet? ${AS_ROOT}$PREFIX/current/bin/opstend setup-code shows the code)"
fi

WEB_HOST="$(sed -n 's/^[[:space:]]*web:[[:space:]]*["'\'']\{0,1\}\([^"'\''#]*\):[0-9]\{1,5\}.*/\1/p' "$CONF/opstend.yaml" | head -n 1)"
URL="https://${ADDR:-$(hostname)}:$WEB_PORT"
ONLY_HERE=no  # a web app on the loopback address answers nobody else
case "$WEB_HOST" in 127.*|localhost|"[::1]") ONLY_HERE=yes; URL="https://127.0.0.1:$WEB_PORT" ;; esac
if [ -n "$JOIN" ]; then
  say "joining the cluster; the node appears under Cluster within a minute"
elif [ -n "$APPLY" ]; then
  say "applying $APPLY"
  "$PREFIX/current/bin/opstend" apply -f "$APPLY" --yes || die "could not apply $APPLY (OpsTend itself is installed)"
fi
# The link only while the node says it is fresh: a member of a cluster takes no code (#916).
FRESH=no
if [ -f "$DATA/setup-code" ] && [ -z "$JOIN" ]; then
  FRESH="$(printf '%s' "$SESSION" | "$REL/bin/python" -I -c 'import json, sys; print("yes" if json.load(sys.stdin).get("setup") else "no")' 2>/dev/null)" \
    || FRESH=unknown
fi
if [ "$FRESH" = yes ]; then
  CODE="$(cat "$DATA/setup-code")"
  FP="$("$REL/bin/python" -c 'import hashlib, ssl; print(":".join(f"{b:02X}" for b in hashlib.sha256(ssl.PEM_cert_to_DER_cert(open("/etc/opstend/tls.crt").read())).digest()))')"
  say "ready. Open this link to set it up (new, or connected to your existing OpsTend):"
  printf '\n    %s/#/setup?code=%s\n\n' "$URL" "$CODE"
  say "setup code:           $CODE   (again: ${AS_ROOT}$PREFIX/current/bin/opstend setup-code)"
  say "certificate SHA-256:  $FP"
elif [ "$CARRIED" = "member" ] && [ -z "$JOIN" ] && [ -n "${ADDR_OF_GUEST:-}" ]; then
  # A member of the OpsTend in this server's guest: that address is the one to open.
  say "ready. OpsTend is at https://$ADDR_OF_GUEST:8443"
else
  if [ "$ONLY_HERE" = yes ]; then
    say "ready. The web app answers only on this machine: $URL"
  else
    say "ready: $URL"
  fi
  [ "$FRESH" != unknown ] || say "not set up yet? ${AS_ROOT}$PREFIX/current/bin/opstend setup-code shows the code"
fi
