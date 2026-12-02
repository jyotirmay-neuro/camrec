<#
Removes the Basler IR Recorder program (not the recordings). Started by
<install dir>\Uninstall.bat or "Apps & features"; runs from %TEMP% so the
install folder itself can be deleted.
#>
param(
    [Parameter(Mandatory = $true)][string]$InstallDir,
    [switch]$Silent
)
$ErrorActionPreference = "Stop"
$AppName = "Basler IR Recorder"
$RegKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BaslerIRRecorder"
Add-Type -AssemblyName System.Windows.Forms

$InstallDir = [System.IO.Path]::GetFullPath($InstallDir.TrimEnd('\', '.'))
if (-not (Test-Path (Join-Path $InstallDir "app\basler_ir_recorder.py"))) {
    if (-not $Silent) { [System.Windows.Forms.MessageBox]::Show("No recorder installation found in $InstallDir.", "$AppName") | Out-Null }
    exit 1
}
$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) }
if ($running) {
    if (-not $Silent) { [System.Windows.Forms.MessageBox]::Show("The recorder is running. Close it first (let it finish its videos).", "$AppName") | Out-Null }
    exit 1
}
if (-not $Silent) {
    $a = [System.Windows.Forms.MessageBox]::Show(
        "Remove the $AppName program from`r`n$InstallDir ?`r`n`r`nYour RECORDINGS are NOT deleted (they are in the folder chosen in the program).`r`n" +
        "The program's settings and logs in that folder are removed.", "$AppName - uninstall", "YesNo", "Question")
    if ($a -ne "Yes") { exit 2 }
}
foreach ($p in @((Join-Path ([Environment]::GetFolderPath("Desktop")) "$AppName.lnk"),
                 (Join-Path ([Environment]::GetFolderPath("Programs")) $AppName))) {
    if (Test-Path $p) { Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue }
}
Remove-Item $RegKey -Recurse -Force -ErrorAction SilentlyContinue
# Only what the installer put there; anything else the user saved in the folder stays.
foreach ($n in "runtime", "app", "logs", "START Basler Recorder.bat", "CHECK this PC.bat",
               "Create desktop shortcut.bat", "HOW TO USE.txt", "Uninstall.bat") {
    $p = Join-Path $InstallDir $n
    if (Test-Path $p) { Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue }
}
if (-not (Get-ChildItem $InstallDir -Force -ErrorAction SilentlyContinue)) { Remove-Item $InstallDir -Force -ErrorAction SilentlyContinue }
if (-not $Silent) { [System.Windows.Forms.MessageBox]::Show("$AppName was removed.", "$AppName - uninstall") | Out-Null }
exit 0
