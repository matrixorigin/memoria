#!/bin/sh
# Offline PowerShell installer regression for Unix hosts with pwsh.
set -eu
installer=$(cd "$(dirname "$0")" && pwd)/install.ps1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export FIXTURE_ROOT="$work" INSTALLER="$installer" TEMP="$work" LOCALAPPDATA="$work/default"
unset MEMORIA_DIR MEMORIA_VERSION MEMORIA_TOOL MEMORIA_API_URL MEMORIA_TOKEN
mkdir -p "$work/path-bin" "$work/second-bin" "$work/archive"
cat > "$work/path-bin/memoria" <<'BIN'
#!/bin/sh
case "$1" in
  --version) echo 'memoria 1.2.3' ;;
  init) printf '%s\n' "$0" >> "$FIXTURE_ROOT/init.log" ;;
  *) exit 1 ;;
esac
BIN
chmod +x "$work/path-bin/memoria"
cp "$work/path-bin/memoria" "$work/path-bin/memoria.exe"
cp "$work/path-bin/memoria" "$work/archive/memoria.exe"
cp "$work/path-bin/memoria" "$work/second-bin/memoria"
export PATH="$work/path-bin:$work/second-bin:$PATH"
# PowerShell's ZIP extraction on Unix need not preserve the executable bit.
# Use the real extraction cmdlet, then restore it on the fixture executable.
cat > "$work/run.ps1" <<'PS'
param([string]$Target)
$ErrorActionPreference = 'Stop'
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($Uri.EndsWith('.zip')) {
        Add-Content "$env:FIXTURE_ROOT/download.log" 'archive'
        Copy-Item "$env:FIXTURE_ROOT/asset.zip" $OutFile
    } else {
        $sha = (Get-FileHash "$env:FIXTURE_ROOT/asset.zip").Hash.ToLower()
        Set-Content $OutFile "$sha  memoria-x86_64-pc-windows-msvc.zip"
    }
}
function Expand-Archive($Path, $DestinationPath, [switch]$Force) {
    Microsoft.PowerShell.Archive\Expand-Archive @PSBoundParameters
    chmod +x "$DestinationPath/memoria.exe"
}
$argsForInstall = @{ Version = 'v1.2.3'; Tool = 'cursor'; Yes = $true }
if ($Target) { $argsForInstall.Dir = $Target }
& $env:INSTALLER @argsForInstall
PS
pwsh -NoProfile -Command 'Compress-Archive "$env:FIXTURE_ROOT/archive/memoria.exe" "$env:FIXTURE_ROOT/asset.zip"'
pwsh -NoProfile -File "$work/run.ps1"
test ! -e "$work/download.log"
test "$(cat "$work/init.log")" = "$work/path-bin/memoria.exe"

target="$work/selected directory"
pwsh -NoProfile -File "$work/run.ps1" "$target"
test -f "$target/memoria.exe" || { echo 'explicit target executable missing' >&2; exit 1; }
test "$(tail -1 "$work/init.log")" = "$target/memoria.exe"
MEMORIA_DIR="$target" pwsh -NoProfile -File "$work/run.ps1"
test "$(wc -l < "$work/download.log")" -eq 1
test "$(tail -1 "$work/init.log")" = "$target/memoria.exe"
test "$(wc -l < "$work/init.log")" -eq 3

# A stale target still needs upgrading even if PATH already has v1.2.3.
sed 's/memoria 1.2.3/memoria 1.0.0/' "$work/archive/memoria.exe" > "$target/memoria.exe"
MEMORIA_DIR="$target" pwsh -NoProfile -File "$work/run.ps1"
test "$(wc -l < "$work/download.log")" -eq 2
test "$("$target/memoria.exe" --version)" = 'memoria 1.2.3'
test "$(wc -l < "$work/init.log")" -eq 4
test "$(tail -1 "$work/init.log")" = "$target/memoria.exe"
