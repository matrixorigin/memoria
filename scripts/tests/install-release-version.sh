#!/bin/sh
set -eu
installer=$(dirname "$0")/../install.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf '%s\n' '#!/bin/sh' 'echo "memoria $FIXTURE_VERSION"' > "$tmp/memoria"
printf '%s\n' '#!/bin/sh' 'touch "$DOWNLOAD_MARKER"' 'exit 1' > "$tmp/curl"
chmod +x "$tmp/memoria" "$tmp/curl"
export PATH="$tmp:$PATH" DOWNLOAD_MARKER="$tmp/download" FIXTURE_VERSION=1.2.3-rc.1

# Stop the stable upgrade at the first offline download attempt.
if sh "$installer" -y -v v1.2.3 -d "$tmp" > "$tmp/log" 2>&1; then
  echo 'Stable upgrade unexpectedly skipped download' >&2
  exit 1
fi
test -f "$DOWNLOAD_MARKER"
rm "$DOWNLOAD_MARKER"

# Exact matches should reuse the installed binary.
for FIXTURE_VERSION in 1.2.3-rc.1 1.2.3; do
  sh "$installer" -y -v "v$FIXTURE_VERSION" -d "$tmp" > "$tmp/log" 2>&1
  test ! -f "$DOWNLOAD_MARKER"
done
