#!/bin/sh
set -eu
installer=$(dirname "$0")/../install.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin" "$tmp/install dir"
# Stop at download so the test is offline and only exercises preparation.
printf '#!/bin/sh\nexit 1\n' > "$tmp/bin/curl"
chmod +x "$tmp/bin/curl"
target="$tmp/install dir"
printf 'keep me\n' > "$target/._memoria_write_test"
if PATH="$tmp/bin:$PATH" sh "$installer" -y -v v0.0.0-test -d "$target" > "$tmp/log" 2>&1; then
  exit 1
fi
grep -qi 'download failed' "$tmp/log"
grep -qx 'keep me' "$target/._memoria_write_test"
[ "$(ls -A "$target")" = ._memoria_write_test ]
