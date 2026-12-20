#!/usr/bin/env sh
# Run the published installer offline with two independent install locations.
set -eu
installer=$(cd "$(dirname "$0")" && pwd)/install.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin" "$work/release" "$work/custom dir"
cat > "$work/bin/memoria" <<'BIN'
#!/bin/sh
case "$1" in
  --version) echo 'memoria 1.2.3' ;;
  init) printf '%s\n' "$0" > "$INIT_LOG" ;;
esac
BIN
chmod +x "$work/bin/memoria"
cp "$work/bin/memoria" "$work/release/memoria"
tar -czf "$work/asset.tar.gz" -C "$work/release" memoria
cat > "$work/bin/curl" <<'CURL'
#!/bin/sh
set -eu
while [ "$1" != -o ]; do shift; done
case "$3" in
  */SHA256SUMS.txt)
    (cd "$(dirname "$2")" && { if command -v sha256sum >/dev/null; then sha256sum memoria-*.tar.gz; else shasum -a 256 memoria-*.tar.gz; fi; }) > "$2" ;;
  */memoria-*.tar.gz)
    cp "$FIXTURE_ARCHIVE" "$2"
    echo download >> "$DOWNLOAD_LOG" ;;
  *) exit 1 ;;
esac
CURL
chmod +x "$work/bin/curl"
export PATH="$work/bin:$PATH" FIXTURE_ARCHIVE="$work/asset.tar.gz"
export INIT_LOG="$work/init.log" DOWNLOAD_LOG="$work/download.log"
run_install() {
  sh "$installer" -y --no-telemetry -v v1.2.3 --tool codex "$@"
}
run_install
test "$(cat "$INIT_LOG")" = "$work/bin/memoria"
test ! -e "$DOWNLOAD_LOG"

run_install -d "$work/custom dir"
test -x "$work/custom dir/memoria"
test "$(cat "$INIT_LOG")" = "$work/custom dir/memoria"
test "$(cat "$DOWNLOAD_LOG")" = download

# Matching target outside PATH is reused on a second explicit install.
run_install --dir "$work/custom dir"
test "$(cat "$INIT_LOG")" = "$work/custom dir/memoria"
test "$(cat "$DOWNLOAD_LOG")" = download

# PATH setup must still work after leaving the installation directory.
(
  cd -P "$work"
  export SHELL=/bin/bash TERM=dumb
  target="$(pwd -P)/custom dir"
  run_install -d './custom dir' > hint.log
  if ! grep -Fq "export PATH=\"$target:\$PATH\"" hint.log; then
    echo "Expected an absolute PATH hint for $target" >&2
    cat hint.log >&2
    exit 1
  fi
  export PATH="$target:$PATH"
  run_install --dir 'custom dir' > configured.log
  if grep -Fq 'is not in your PATH' configured.log; then
    echo 'Reported an already configured absolute path as missing' >&2
    exit 1
  fi
)
test "$(cat "$DOWNLOAD_LOG")" = download
