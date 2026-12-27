# Builds release\hlrn_ps5_gamepad.exe. The first run makes a separate environment for PyInstaller.
$root = Split-Path $PSScriptRoot
$py = "$root\build\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    python -m venv --system-site-packages "$root\build\.venv"
    & $py -m pip install -q --disable-pip-version-check pyinstaller
}
& $py -m PyInstaller "$PSScriptRoot\hlrn_ps5_gamepad.spec" --noconfirm --log-level WARN --distpath "$root\release" --workpath "$root\build\work"
exit $LASTEXITCODE
