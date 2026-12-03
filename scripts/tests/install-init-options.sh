#!/bin/sh
set -eu
installer=$(dirname "$0")/../install.sh
for option in --api-url --token; do
  for tool in '' codex; do
    set -- "$option" placeholder
    if [ -n "$tool" ]; then set -- "$@" --tool "$tool"; fi
    if sh "$installer" -n -v v1.2.3 "$@" >/dev/null 2>&1; then
      echo "accepted incomplete init options ($option, tool='$tool')" >&2
      exit 1
    fi
  done
done
if sh "$installer" -n -v v1.2.3 --api-url example --token placeholder >/dev/null 2>&1; then
  echo "accepted init credentials without a tool" >&2
  exit 1
fi
if sh "$installer" -n -v v1.2.3 --tool codex --api-url '' --token '' >/dev/null 2>&1; then
  echo "accepted empty unattended credentials" >&2
  exit 1
fi
for mode in install interactive unattended; do
  set --
  case "$mode" in
    interactive) set -- --tool codex ;;
    unattended) set -- --tool codex --api-url example --token placeholder ;;
  esac
  sh "$installer" -n -v v1.2.3 "$@" | grep -q '^URL: '
done
