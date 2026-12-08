#!/usr/bin/env sh
# Exercise a failed upgrade and a successful retry using a local release.
set -eu
umask 077
installer=$(dirname "$0")/install.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
dest="$tmp/install dir"
mkdir -p "$dest" "$tmp/mock" "$tmp/release"
printf '%s\n' '#!/bin/sh' 'echo "memoria 1.0.0"' > "$dest/memoria"
chmod +x "$dest/memoria"
export FIXTURE="$tmp/release"
cat > "$tmp/mock/curl" <<'CURL'
#!/bin/sh
while [ "$1" != -o ]; do shift; done
case "$3" in
  */SHA256SUMS.txt) cp "$FIXTURE/SHA256SUMS.txt" "$2" ;;
  *) cp "$FIXTURE/asset.tar.gz" "$2" ;;
esac
CURL
chmod +x "$tmp/mock/curl"
PATH="$tmp/mock:$dest:$PATH"
export PATH
url=$(sh "$installer" -n -v v2.0.0 | sed -n 's/^URL: //p')
asset=${url##*/}
pack() {
  tar -czf "$FIXTURE/asset.tar.gz" -C "$FIXTURE" "$1"
  if command -v sha256sum >/dev/null; then
    hash=$(sha256sum "$FIXTURE/asset.tar.gz")
  else
    hash=$(shasum -a 256 "$FIXTURE/asset.tar.gz")
  fi
  printf '%s  %s\n' "${hash%% *}" "$asset" > "$FIXTURE/SHA256SUMS.txt"
}
install_release() {
  sh "$installer" -y --no-telemetry -v v2.0.0 -d "$dest"
}
touch "$FIXTURE/README"
pack README
if install_release; then exit 1; fi
[ "$("$dest/memoria" --version)" = "memoria 1.0.0" ]
printf '%s\n' '#!/bin/sh' 'echo "memoria 2.0.0"' > "$FIXTURE/memoria"
pack memoria
install_release
[ "$("$dest/memoria" --version)" = "memoria 2.0.0" ]
[ "$(ls -A "$dest")" = memoria ]
[ "$(find "$dest/memoria" -perm 700 -print)" = "$dest/memoria" ]

# A failing executable can still print the requested version before exiting.
printf '%s\n' '#!/bin/sh' 'echo "memoria 2.0.0"' 'exit 1' > "$dest/memoria"
install_release
"$dest/memoria" --version >/dev/null
