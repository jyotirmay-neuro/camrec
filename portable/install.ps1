<#
Installer for the Basler IR Recorder. Runs from BaslerRecorder_Setup.exe
(IExpress unpacks BaslerRecorder.zip + this script into a temp folder).

No administrator rights needed. Installs to C:\BaslerRecorder by default
(any local folder can be chosen), creates Desktop + Start-menu shortcuts and
an "Apps & features" entry for uninstalling.

An earlier version is UNINSTALLED FIRST, with this package's own uninstaller
(never the old version's), and only then is the new one installed. That is
what keeps an upgrade from leaving a mixture of two versions behind: files an
older version shipped and this one no longer does are gone, as are its
shortcuts and its "Apps & features" entry. Every installation the setup can
find is removed - the one in the registry and the one in the chosen folder,
when they are not the same place.

Kept across the upgrade, because they belong to the PC and not to the version:
    app\recorder_settings.json      measured encoder speed, chosen folder, ...
    logs\, app\logs\                this PC's program logs
Recordings are never touched (they live in the folder chosen in the program),
and neither is anything else the user put in the install folder.

    powershell -ExecutionPolicy Bypass -File install.ps1                 interactive
    powershell -ExecutionPolicy Bypass -File install.ps1 -Silent -Target D:\BaslerRecorder
    powershell -ExecutionPolicy Bypass -File install.ps1 -KeepOldFiles   install over, no uninstall first
#>
param(
    [string]$Target = "C:\BaslerRecorder",
    [switch]$Silent,
    [switch]$NoShortcuts,
    [switch]$NoRegistry,
    [switch]$NoCheck,
    [switch]$KeepOldFiles,
    [string]$Zip = (Join-Path $PSScriptRoot "BaslerRecorder.zip")
)
$ErrorActionPreference = "Stop"
$AppName = "Basler IR Recorder"
$RegKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BaslerIRRecorder"

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Say($msg) { Write-Host $msg }
function Fail($msg) {
    if ($Silent) { Write-Error $msg } else {
        [System.Windows.Forms.MessageBox]::Show($msg, "$AppName - setup", "OK", "Error") | Out-Null
    }
    exit 1
}

if (-not (Test-Path $Zip)) { Fail "BaslerRecorder.zip not found next to the installer ($Zip)." }
$version = "5.3"
$prev = (Get-ItemProperty -Path $RegKey -ErrorAction SilentlyContinue)
# Where an upgrade goes by default: back where the last one went, so nobody has
# to remember the folder. A -Target the caller actually passed wins over it,
# otherwise an explicit "install to D:\..." would be silently ignored.
if ($prev -and $prev.InstallLocation -and -not $PSBoundParameters.ContainsKey('Target')) {
    $Target = $prev.InstallLocation
}

$doDesktop = -not $NoShortcuts
$doStart = -not $NoShortcuts
$doCheck = -not $NoCheck

# ---------------------------------------------------------------- dialog
if (-not $Silent) {
    $f = New-Object System.Windows.Forms.Form
    $f.Text = "$AppName v$version - setup"
    $f.Size = New-Object System.Drawing.Size(560, 330)
    $f.StartPosition = "CenterScreen"
    $f.FormBorderStyle = "FixedDialog"; $f.MaximizeBox = $false
    $l = New-Object System.Windows.Forms.Label
    $l.Text = "Installs the recorder (Python, camera library and ffmpeg included - no internet needed).`r`n" +
              "Use a LOCAL drive. An earlier version is removed first; its settings and logs are kept,`r`n" +
              "and recordings are never touched. The PC also needs the Basler pylon USB camera driver."
    $l.Location = "12,12"; $l.Size = "520,54"; $f.Controls.Add($l)
    $t = New-Object System.Windows.Forms.TextBox
    $t.Text = $Target; $t.Location = "12,78"; $t.Size = "420,24"; $f.Controls.Add($t)
    $b = New-Object System.Windows.Forms.Button
    $b.Text = "Browse..."; $b.Location = "440,76"; $b.Size = "90,26"; $f.Controls.Add($b)
    $b.Add_Click({
        $d = New-Object System.Windows.Forms.FolderBrowserDialog
        $d.Description = "Install the Basler IR Recorder into (a folder 'BaslerRecorder' is used as is):"
        if ($d.ShowDialog() -eq "OK") {
            $p = $d.SelectedPath
            if ((Split-Path -Leaf $p) -ne "BaslerRecorder") { $p = Join-Path $p "BaslerRecorder" }
            $t.Text = $p
        }
    })
    $c1 = New-Object System.Windows.Forms.CheckBox; $c1.Text = "Desktop shortcut"; $c1.Checked = $true
    $c1.Location = "12,116"; $c1.Size = "400,22"; $f.Controls.Add($c1)
    $c2 = New-Object System.Windows.Forms.CheckBox; $c2.Text = "Start-menu entries"; $c2.Checked = $true
    $c2.Location = "12,140"; $c2.Size = "400,22"; $f.Controls.Add($c2)
    $c3 = New-Object System.Windows.Forms.CheckBox
    $c3.Text = "Check this PC after installing (camera, GPU, encoder speed - about 2 minutes)"
    $c3.Checked = $true; $c3.Location = "12,164"; $c3.Size = "520,22"; $f.Controls.Add($c3)
    $ok = New-Object System.Windows.Forms.Button; $ok.Text = "Install"; $ok.Location = "330,240"; $ok.Size = "95,30"
    $ok.DialogResult = "OK"; $f.AcceptButton = $ok; $f.Controls.Add($ok)
    $ca = New-Object System.Windows.Forms.Button; $ca.Text = "Cancel"; $ca.Location = "435,240"; $ca.Size = "95,30"
    $ca.DialogResult = "Cancel"; $f.CancelButton = $ca; $f.Controls.Add($ca)
    if ($f.ShowDialog() -ne "OK") { exit 2 }
    $Target = $t.Text.Trim(); $doDesktop = $c1.Checked; $doStart = $c2.Checked; $doCheck = $c3.Checked
}

# ---------------------------------------------------------------- checks
$Target = [System.IO.Path]::GetFullPath($Target)
$drive = New-Object System.IO.DriveInfo ([System.IO.Path]::GetPathRoot($Target))
if ($drive.DriveType -ne "Fixed") { Fail "$Target is not on a local fixed drive (it is $($drive.DriveType)). Choose a local drive." }
if ($Target -like "$env:ProgramFiles*" -or $Target -like "${env:ProgramFiles(x86)}*") {
    Fail "Please do not install under Program Files: the program saves its settings and logs next to itself. Use e.g. C:\BaslerRecorder."
}
$needBytes = 900MB
if ($drive.AvailableFreeSpace -lt $needBytes) { Fail "Not enough free space on $($drive.Name) (needs about 0.9 GB)." }

# Every place an earlier version may sit: the one the registry remembers and
# the folder being installed into, which are usually but not always the same
# (someone can point the setup somewhere else, or have removed the registry
# entry by hand). Only folders that really hold an installation count.
function Test-Installed($dir) {
    return ($dir -and (Test-Path (Join-Path $dir "app\basler_ir_recorder.py")))
}
$old = New-Object System.Collections.Generic.List[string]
foreach ($d in @($(if ($prev) { $prev.InstallLocation }), $Target)) {
    if (-not $d) { continue }
    try { $full = [System.IO.Path]::GetFullPath($d.TrimEnd('\', '.')) } catch { continue }
    if ((Test-Installed $full) -and -not ($old | Where-Object { $_ -ieq $full })) { $old.Add($full) }
}

# Nothing may be deleted or replaced while it is running.
foreach ($d in (@($Target) + $old | Select-Object -Unique)) {
    $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($d, [StringComparison]::OrdinalIgnoreCase) }
    if ($running) { Fail "The recorder is running from $d. Close it (and let it finish its videos) first, then run the setup again." }
}

# ---------------------------------------------------------------- install
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("BaslerRecorder_setup_" + [guid]::NewGuid().ToString("N"))
try {
    Say "Unpacking ..."
    [System.IO.Compression.ZipFile]::ExtractToDirectory($Zip, $tmp)
    $src = Join-Path $tmp "BaslerRecorder"
    if (-not (Test-Path (Join-Path $src "app\basler_ir_recorder.py"))) { Fail "The package is incomplete." }

    # What belongs to this PC rather than to the version. Set aside BEFORE the
    # old version is removed, because the uninstaller takes app\ and logs\ with
    # it, and put back after the new files are in place.
    $keep = Join-Path $tmp "_keep"
    New-Item -ItemType Directory -Force $keep | Out-Null
    foreach ($d in (@($Target) + $old | Select-Object -Unique)) {
        $settings = Join-Path $d "app\recorder_settings.json"
        if ((Test-Path $settings) -and -not (Test-Path (Join-Path $keep "recorder_settings.json"))) {
            Copy-Item $settings $keep -Force
            Say "Keeping your settings from $d."
        }
        # app\logs is where the program writes by default; logs\ is there when
        # someone ran it with --log-dir. Each goes back where it came from.
        foreach ($l in @(@{rel = "app\logs"; as = "logs_app" }, @{rel = "logs"; as = "logs_root" })) {
            $p = Join-Path $d $l.rel
            if ((Test-Path $p) -and -not (Test-Path (Join-Path $keep $l.as))) {
                Copy-Item $p (Join-Path $keep $l.as) -Recurse -Force -ErrorAction SilentlyContinue
                Say "Keeping this PC's logs from $d\$($l.rel)."
            }
        }
    }

    # ------------------------------------------------------------ remove the old version first
    # With THIS package's uninstaller, not the installed one: the old version's
    # script is whatever shipped back then, while this one's contract is known.
    # It runs from %TEMP% so it can delete the folder it came from.
    if ($old.Count -and -not $KeepOldFiles) {
        $unins = Join-Path $tmp "uninstall.ps1"
        Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1") $unins -Force
        foreach ($d in $old) {
            Say "Removing the installed version in $d ..."
            & powershell -NoProfile -ExecutionPolicy Bypass -File $unins -InstallDir $d -Silent
            if (Test-Installed $d) {
                Fail "The version already installed in $d could not be removed. Remove it from 'Apps & features' (or run $d\Uninstall.bat), then run this setup again."
            }
        }
    } else {
        # -KeepOldFiles: install over the top. runtime and app hold no user data.
        foreach ($d in "runtime", "app") {
            $p = Join-Path $Target $d
            if (Test-Path $p) { Remove-Item $p -Recurse -Force }
        }
    }

    New-Item -ItemType Directory -Force $Target | Out-Null
    Say "Copying files to $Target ..."
    Get-ChildItem $src | ForEach-Object { Copy-Item $_.FullName $Target -Recurse -Force }
    if (Test-Path (Join-Path $keep "recorder_settings.json")) {
        Copy-Item (Join-Path $keep "recorder_settings.json") (Join-Path $Target "app") -Force
    }
    foreach ($l in @(@{as = "logs_app"; rel = "app\logs" }, @{as = "logs_root"; rel = "logs" })) {
        $s = Join-Path $keep $l.as
        if (Test-Path $s) {
            $dst = Join-Path $Target $l.rel
            if (Test-Path $dst) { Remove-Item $dst -Recurse -Force -ErrorAction SilentlyContinue }
            Copy-Item $s $dst -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1") (Join-Path $Target "runtime") -Force
    Set-Content -Path (Join-Path $Target "Uninstall.bat") -Encoding ASCII -Value @(
        '@echo off',
        'copy /y "%~dp0runtime\uninstall.ps1" "%TEMP%\BaslerRecorder_uninstall.ps1" >nul',
        'powershell -NoProfile -ExecutionPolicy Bypass -File "%TEMP%\BaslerRecorder_uninstall.ps1" -InstallDir "%~dp0."'
    )

    # quick test that the bundled Python + program start
    $py = Join-Path $Target "runtime\python.exe"
    & $py -m py_compile (Join-Path $Target "app\basler_ir_recorder.py")
    if ($LASTEXITCODE) { Fail "The installed program does not start (python check failed)." }

    # ------------------------------------------------------------ shortcuts
    $shell = New-Object -ComObject WScript.Shell
    function New-Lnk($path, $target, $arguments, $desc) {
        $s = $shell.CreateShortcut($path)
        $s.TargetPath = $target; $s.Arguments = $arguments; $s.WorkingDirectory = $Target
        $s.Description = $desc; $s.Save()
    }
    $pyw = Join-Path $Target "runtime\pythonw.exe"
    $prog = '"' + (Join-Path $Target "app\basler_ir_recorder.py") + '"'
    if ($doDesktop) {
        New-Lnk (Join-Path ([Environment]::GetFolderPath("Desktop")) "$AppName.lnk") $pyw $prog "$AppName v$version"
    }
    $sm = Join-Path ([Environment]::GetFolderPath("Programs")) $AppName
    if ($doStart) {
        New-Item -ItemType Directory -Force $sm | Out-Null
        New-Lnk (Join-Path $sm "$AppName.lnk") $pyw $prog "$AppName v$version"
        New-Lnk (Join-Path $sm "CHECK this PC.lnk") (Join-Path $Target "CHECK this PC.bat") "" "Camera, GPU, encoder speed, disks"
        New-Lnk (Join-Path $sm "HOW TO USE.lnk") (Join-Path $Target "HOW TO USE.txt") "" "How to record"
        New-Lnk (Join-Path $sm "Uninstall.lnk") (Join-Path $Target "Uninstall.bat") "" "Remove the recorder (not the recordings)"
    }

    # ------------------------------------------------------------ Apps & features
    if (-not $NoRegistry) {
        New-Item -Path $RegKey -Force | Out-Null
        $size = [int]((Get-ChildItem $Target -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
        $vals = @{
            DisplayName = "$AppName"; DisplayVersion = $version; Publisher = "Behaviour setup";
            InstallLocation = $Target; UninstallString = '"' + (Join-Path $Target "Uninstall.bat") + '"';
            DisplayIcon = $pyw; NoModify = 1; NoRepair = 1; EstimatedSize = $size
        }
        foreach ($k in $vals.Keys) {
            $type = if ($vals[$k] -is [int]) { "DWord" } else { "String" }
            New-ItemProperty -Path $RegKey -Name $k -Value $vals[$k] -PropertyType $type -Force | Out-Null
        }
    }
} finally {
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}

Say "Installed: $Target"
if ($doCheck) {
    Start-Process -FilePath (Join-Path $Target "CHECK this PC.bat") -WorkingDirectory $Target
}
if (-not $Silent) {
    [System.Windows.Forms.MessageBox]::Show(
        "$AppName v$version is installed in`r`n$Target`r`n`r`nStart it with the desktop shortcut or from the Start menu." +
        $(if ($doCheck) { "`r`n`r`nThe PC check is running in a separate window." } else { "" }),
        "$AppName - setup", "OK", "Information") | Out-Null
}
exit 0
