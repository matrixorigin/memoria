#!/bin/sh
# Offline integration test for both installers. Requires pwsh on a Unix host.
set -eu
scripts=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PATH="$work:$PATH" LOCALAPPDATA="$work" TEMP="$work" ATTEMPTS="$work/attempts"
export INSTALL_PS1="$scripts/install.ps1"
unset MEMORIA_TOOL MEMORIA_API_URL MEMORIA_TOKEN MEMORIA_DIR
cat > "$work/memoria" <<'CLI'
#!/bin/sh
test "$1" = --version || exit 1
echo "memoria $INSTALLED"
CLI
cat > "$work/curl" <<'CURL'
#!/bin/sh
echo download >> "$ATTEMPTS"
exit 1
CURL
# install.ps1 looks for memoria.exe inside an explicit -Dir; pwsh on Unix runs it via its shebang.
cp "$work/memoria" "$work/memoria.exe"
chmod +x "$work/memoria" "$work/memoria.exe" "$work/curl"
cat > "$work/run.ps1" <<'PS'
function Invoke-WebRequest {
    Add-Content $env:ATTEMPTS 'download'
    throw 'Offline test stopped at download'
}
& $env:INSTALL_PS1 -Version $env:REQUESTED -Dir $env:TEMP -Yes
PS

check() {
    export INSTALLED="$1" REQUESTED="v$2"
    expected=$3
    for installer in sh pwsh; do
        : > "$ATTEMPTS"
        result=0
        if [ "$installer" = sh ]; then
            sh "$scripts/install.sh" -v "$REQUESTED" -d "$work" -y --no-telemetry > "$work/out" 2>&1 || result=$?
        else
            pwsh -NoProfile -NonInteractive -File "$work/run.ps1" > "$work/out" 2>&1 || result=$?
        fi
        if [ "$expected" = skip ] && [ "$result" -eq 0 ] && [ ! -s "$ATTEMPTS" ]; then continue; fi
        if [ "$expected" = download ] && [ "$result" -ne 0 ] && [ -s "$ATTEMPTS" ]; then continue; fi
        echo "$installer: installed=$1 requested=$2 expected=$expected exit=$result" >&2
        failed=1
    done
}
failed=0
check 1.2.3-rc.1 1.2.3 download
check 1.2.3-rc.1 1.2.3-rc.1 skip
check 1.2.3-rc.A 1.2.3-rc.a download
check 1.2.3+build.1 1.2.3+build.2 download
check 1.2.3 1.2.3 skip
exit "$failed"
