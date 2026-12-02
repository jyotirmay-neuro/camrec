<#
Builds the self-contained, OFFLINE "BaslerRecorder" folder for the recording PC:

    BaslerRecorder\
        START Basler Recorder.bat     double-click to run (no console window)
        CHECK this PC.bat             camera / ffmpeg / RAM / disk check
        Create desktop shortcut.bat
        HOW TO USE.txt
        app\basler_ir_recorder.py     the program (+ README.md)
        runtime\                      standalone Python + numpy, opencv, pillow,
                                      pypylon (pylon runtime) and ffmpeg

Needs internet + uv on THIS (build) PC only. The recording PC needs nothing
except the Basler pylon USB driver.

    powershell -ExecutionPolicy Bypass -File build_portable.ps1            full build
    powershell -ExecutionPolicy Bypass -File build_portable.ps1 -AppOnly   refresh app\ only

Outputs in dist\:  BaslerRecorder\ (portable folder), BaslerRecorder.zip (portable,
unzip anywhere), BaslerRecorder_Setup.exe (click to install; -NoInstaller skips it).
#>
param(
    [string]$Out = (Join-Path $PSScriptRoot "dist\BaslerRecorder"),
    [string]$PyVer = "3.13",
    [switch]$AppOnly,
    [switch]$NoZip,
    [switch]$NoInstaller
)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot

function Find-Uv {
    $c = Get-Command uv -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $p = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $p) { return $p }
    throw 'uv not found. Install: powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
}

if (-not $AppOnly) {
    $uv = Find-Uv
    if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
    New-Item -ItemType Directory -Force (Join-Path $Out "app") | Out-Null

    Write-Host "== standalone Python $PyVer"
    & $uv python install $PyVer
    if ($LASTEXITCODE) { throw "uv python install failed" }
    $pyexe = (& $uv python find --managed-python $PyVer | Select-Object -First 1).Trim()
    Copy-Item (Split-Path -Parent $pyexe) (Join-Path $Out "runtime") -Recurse
    Get-ChildItem (Join-Path $Out "runtime") -Recurse -Filter "EXTERNALLY-MANAGED" | Remove-Item -Force

    Write-Host "== packages (requirements.txt)"
    $rt = Join-Path $Out "runtime\python.exe"
    & $uv pip install --python $rt --target (Join-Path $Out "runtime\Lib\site-packages") -r (Join-Path $src "requirements.txt")
    if ($LASTEXITCODE) { throw "package install failed" }
}

Write-Host "== app + launchers"
Copy-Item (Join-Path $src "basler_ir_recorder.py") (Join-Path $Out "app") -Force
Copy-Item (Join-Path $src "docs\user_guide_v5.4.md") (Join-Path $Out "app\README.md") -Force
Copy-Item (Join-Path $src "portable\make_shortcut.ps1") (Join-Path $Out "runtime") -Force
foreach ($f in "START Basler Recorder.bat", "CHECK this PC.bat", "Create desktop shortcut.bat", "HOW TO USE.txt") {
    Copy-Item (Join-Path $src "portable\$f") $Out -Force
}

$rt = Join-Path $Out "runtime\python.exe"
& $rt -m py_compile (Join-Path $Out "app\basler_ir_recorder.py")
if ($LASTEXITCODE) { throw "app does not compile" }

# Per-PC files must never ship: settings (folder, video choice, measured encoder
# speed) and logs of anyone who ran the program from this build folder. They are
# moved aside for the self-check + packaging and put back afterwards.
$perPc = @("app\recorder_settings.json", "app\logs", "logs")
# Same drive as the build folder, so setting aside is a rename (never a copy + delete).
$stash = Join-Path (Split-Path -Parent $Out) ".build_stash"
if (Test-Path $stash) {
    throw "$stash exists from an interrupted build: move its contents back into $Out (app\...) first."
}
New-Item -ItemType Directory -Force $stash | Out-Null
try {
foreach ($rel in $perPc) {
    $p = Join-Path $Out $rel
    if (Test-Path $p) {
        Move-Item -LiteralPath $p -Destination (Join-Path $stash ($rel -replace '\\', '__'))
        Write-Host "   (set aside for packaging: $rel)"
    }
}
Write-Host "== self-check of the bundle"
& $rt (Join-Path $Out "app\basler_ir_recorder.py") --self-check
if ($LASTEXITCODE) { throw "self-check failed" }
# The self-check saved THIS (build) PC's encoder speed; recording PCs measure their own.
foreach ($rel in $perPc) {
    $p = Join-Path $Out $rel
    if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}

if (-not $NoZip) {
    $zip = "$Out.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Write-Host "== zipping -> $zip"
    Compress-Archive -Path $Out -DestinationPath $zip -CompressionLevel Optimal
    "{0:N0} MB" -f ((Get-Item $zip).Length / 1MB)

    if (-not $NoInstaller) {
        # Click-to-install EXE, made with IExpress (part of Windows): it unpacks
        # the zip + install.ps1 to a temp folder and runs setup.cmd.
        # IExpress cannot take a quoted SED path, so everything is staged in a
        # temp folder without spaces (8.3 short name if TEMP itself has spaces).
        $dist = Split-Path -Parent $Out
        $finalExe = Join-Path $dist "BaslerRecorder_Setup.exe"
        $payload = Join-Path $env:TEMP ("brsetup_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
        New-Item -ItemType Directory -Force $payload | Out-Null
        if ($payload.Contains(" ")) {
            $payload = (cmd /c "for %I in (`"$payload`") do @echo %~sI").Trim()
        }
        if ($payload.Contains(" ")) { throw "No space-free temp folder for IExpress: $payload" }
        $setupExe = Join-Path $payload "BaslerRecorder_Setup.exe"
        Copy-Item $zip (Join-Path $payload "BaslerRecorder.zip")
        $ver = [regex]::Match((Get-Content (Join-Path $src "basler_ir_recorder.py") -Raw), 'APP_NAME = "Basler IR Recorder v([0-9.]+)"').Groups[1].Value
        if (-not $ver) { throw "APP_NAME version not found in basler_ir_recorder.py" }
        # The installer shows this version; a silent miss here would ship a setup
        # claiming the wrong one, so the line must match and be replaced exactly once.
        $insRaw = Get-Content (Join-Path $src "portable\install.ps1") -Raw
        $hits = ([regex]'(?m)^\$version = "[0-9.]+"').Matches($insRaw).Count
        if ($hits -ne 1) { throw "portable\install.ps1: expected exactly one '`$version = `"x.y`"' line, found $hits" }
        # '$$' is how a literal '$' is written in a .NET replacement string.
        ([regex]'(?m)^\$version = "[0-9.]+"').Replace($insRaw, '$$version = "' + $ver + '"') |
            Set-Content (Join-Path $payload "install.ps1") -Encoding UTF8
        Copy-Item (Join-Path $src "portable\uninstall.ps1") $payload
        Copy-Item (Join-Path $src "portable\setup.cmd") $payload
        $sed = Join-Path $payload "setup.sed"
        @"
[Version]
Class=IEXPRESS
SEDVersion=3
[Options]
PackagePurpose=InstallApp
ShowInstallProgramWindow=1
HideExtractAnimation=0
UseLongFileName=1
InsideCompressed=0
CAB_FixedSize=0
CAB_ResvCodeSigning=0
RebootMode=N
InstallPrompt=%InstallPrompt%
DisplayLicense=%DisplayLicense%
FinishMessage=%FinishMessage%
TargetName=%TargetName%
FriendlyName=%FriendlyName%
AppLaunched=%AppLaunched%
PostInstallCmd=%PostInstallCmd%
AdminQuietInstCmd=%AdminQuietInstCmd%
UserQuietInstCmd=%UserQuietInstCmd%
SourceFiles=SourceFiles
[Strings]
InstallPrompt=
DisplayLicense=
FinishMessage=
TargetName=$setupExe
FriendlyName=Basler IR Recorder v$ver setup
AppLaunched=cmd /c setup.cmd
PostInstallCmd=<None>
AdminQuietInstCmd=cmd /c setup.cmd -Silent
UserQuietInstCmd=cmd /c setup.cmd -Silent
FILE0="BaslerRecorder.zip"
FILE1="install.ps1"
FILE2="uninstall.ps1"
FILE3="setup.cmd"
[SourceFiles]
SourceFiles0=$payload\
[SourceFiles0]
%FILE0%=
%FILE1%=
%FILE2%=
%FILE3%=
"@ | Set-Content $sed -Encoding ASCII
        Write-Host "== installer (IExpress) -> $finalExe"
        $p = Start-Process -FilePath (Join-Path $env:WINDIR "System32\iexpress.exe") -ArgumentList "/N /Q /M $sed" -Wait -PassThru
        if (-not (Test-Path $setupExe)) { throw "IExpress did not build the installer (exit $($p.ExitCode))" }
        if (Test-Path $finalExe) { Remove-Item $finalExe -Force }
        Move-Item $setupExe $finalExe
        "{0:N0} MB" -f ((Get-Item $finalExe).Length / 1MB)
        Remove-Item $payload -Recurse -Force
    }
}
} finally {
    # this PC's own settings / logs back into the build folder (not in the packages)
    foreach ($rel in $perPc) {
        $s = Join-Path $stash ($rel -replace '\\', '__')
        if (Test-Path $s) {
            $p = Join-Path $Out $rel
            if (Test-Path $p) { Remove-Item $p -Recurse -Force }    # only what the self-check just made
            Move-Item -LiteralPath $s -Destination $p
        }
    }
    if (-not (Get-ChildItem $stash -Force)) { Remove-Item $stash -Force }
    else { Write-Warning "Some per-PC files are still in $stash - move them back into $Out by hand." }
}
Write-Host "DONE: $Out"
