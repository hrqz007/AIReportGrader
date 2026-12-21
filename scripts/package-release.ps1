$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root "runtime\python\python.exe"
if (!(Test-Path -LiteralPath $Python)) {
    throw "Bundled Python runtime was not found."
}
& $Python -B -X utf8 (Join-Path $PSScriptRoot "build_portable.py")
if ($LASTEXITCODE -ne 0) {
    throw "Portable package creation failed (exit $LASTEXITCODE)."
}
