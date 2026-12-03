#!/bin/sh
set -eu
installer=$(dirname "$0")/../install.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/curl" <<'MOCK'
#!/bin/sh
printf '%s' "$REDIRECT"
exit "$CURL_STATUS"
MOCK
chmod +x "$tmp/curl"
export PATH="$tmp:$PATH" REDIRECT='https://github.com/example/repo/releases/tag/v1.2.3' CURL_STATUS=0
run() { sh "$installer" -v latest --dry-run; }
run > "$tmp/log"
grep -q '/releases/download/v1.2.3/' "$tmp/log"
for CURL_STATUS in 22 0; do
  if [ "$CURL_STATUS" = 0 ]; then REDIRECT=''; fi
  if run > "$tmp/log" 2>&1; then
    echo 'Unexpected success resolving latest release' >&2
    exit 1
  fi
  grep -q 'Could not resolve the latest release' "$tmp/log"
done
