#!/bin/sh
set -eu
installer=$(dirname "$0")/../install.sh
# Pin the version and include a real dry run to keep regressions offline.
if output=$(sh "$installer" -v v1.2.3 --dryrun -n 2>&1); then
  echo 'Installer accepted a misspelled option' >&2
  exit 1
fi
printf '%s\n' "$output" | grep -Fq 'Unknown installer argument'
output=$(sh "$installer" -v v1.2.3 --dry-run)
printf '%s\n' "$output" | grep -Fq '/releases/download/v1.2.3/'
