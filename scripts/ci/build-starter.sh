#!/bin/sh
# Build the secret starter (src/opstend/proxmox/starter/envfile.c) as a static program for
# amd64 and arm64, with a list of checksums next to them. The wheel ships them, so a
# Proxmox host needs no compiler. Needs gcc, libc6-dev and, for arm64,
# gcc-aarch64-linux-gnu and libc6-dev-arm64-cross (as on an amd64 runner).
set -eu
here=$(cd "$(dirname "$0")/../.." && pwd)
dir="$here/src/opstend/proxmox/starter"
out="$dir/bin"
rm -rf "$out"
mkdir -p "$out"
flags="-O2 -static -Wall -Werror -s"
gcc $flags -o "$out/opstend-envfile-amd64" "$dir/envfile.c"
aarch64-linux-gnu-gcc $flags -o "$out/opstend-envfile-arm64" "$dir/envfile.c"
(cd "$out" && sha256sum opstend-envfile-amd64 opstend-envfile-arm64 > SHA256SUMS)
# It must work: a file becomes an environment variable.
tmp=$(mktemp -d)
printf 'secret-value\n' > "$tmp/A_SECRET"
test "$("$out/opstend-envfile-amd64" "$tmp" -- /usr/bin/printenv A_SECRET)" = secret-value
# And words from its file reach the program as they are: quotes, an empty one, two lines.
printf '%s\0' /usr/bin/printf '[%s]' "it's \"so\"" '' 'two
lines' > "$tmp/.args"
test "$("$out/opstend-envfile-amd64" "$tmp" --args)" = "[it's \"so\"][][two
lines]"
rm -rf "$tmp"
file "$out"/opstend-envfile-* | sed 's/^/built: /'
