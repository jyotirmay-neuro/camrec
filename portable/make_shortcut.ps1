# Creates "Basler IR Recorder" on the desktop. Lives in <bundle>\runtime\.
$bundle = Split-Path -Parent $PSScriptRoot
$desktop = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desktop "Basler IR Recorder.lnk"
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = Join-Path $bundle "runtime\pythonw.exe"
$s.Arguments = '"' + (Join-Path $bundle "app\basler_ir_recorder.py") + '"'
$s.WorkingDirectory = $bundle
$s.Description = "Basler IR Recorder (every frame verified)"
$s.Save()
Write-Host "Shortcut created: $lnk"
Write-Host "If you move this folder, run this again."
