#!/bin/sh
# Run the Windows installer with pwsh on Unix, using an offline CLI fixture.
set -eu
installer=$(cd "$(dirname "$0")" && pwd)/install.ps1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PATH="$work:$PATH" LOCALAPPDATA="$work" INIT_LOG="$work/calls"
unset MEMORIA_DIR MEMORIA_VERSION MEMORIA_TOOL MEMORIA_API_URL MEMORIA_TOKEN
cat > "$work/memoria" <<'CLI'
#!/bin/sh
case "$1" in
    --version) echo 'memoria 1.2.3' ;;
    init) echo init >> "$INIT_LOG"; exit "$INIT_STATUS" ;;
    *) exit 99 ;;
esac
CLI
chmod +x "$work/memoria"
cp "$work/memoria" "$work/memoria.exe"

for mode in interactive configured; do
    set -- -Tool cursor
    if [ "$mode" = configured ]; then
        set -- "$@" -ApiUrl http://localhost -Token test-only
    fi
    for status in 0 23; do
        : > "$INIT_LOG"
        result=0
        INIT_STATUS=$status pwsh -NoProfile -NonInteractive -File "$installer" \
            -Version v1.2.3 -Yes "$@" > "$work/output" 2>&1 || result=$?
        test "$(cat "$INIT_LOG")" = init
        if [ "$status" -eq 0 ]; then
            test "$result" -eq 0
        elif [ "$result" -eq 0 ]; then
            echo "$mode init failed with $status but installer reported success" >&2
            exit 1
        fi
    done
done
