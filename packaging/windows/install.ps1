<# Install camrec separately from the legacy recorder. Run elevated. #>
param(
    [string]$Source = (Join-Path $PSScriptRoot '..\..\dist\camrec'),
    [string]$Destination = 'C:\camrec',
    [switch]$NoRegistry
)
$ErrorActionPreference = 'Stop'
$sourcePath = [System.IO.Path]::GetFullPath($Source)
$destPath = [System.IO.Path]::GetFullPath($Destination)
if (-not (Test-Path -LiteralPath (Join-Path $sourcePath 'runtime\python.exe'))) {
    throw "No camrec portable runtime found in $sourcePath"
}
if ($destPath -eq [System.IO.Path]::GetPathRoot($destPath)) { throw 'Refusing a drive-root destination' }
New-Item -ItemType Directory -Force -Path $destPath | Out-Null
Copy-Item -LiteralPath (Join-Path $sourcePath 'runtime') -Destination $destPath -Recurse -Force
foreach ($name in 'START camrec.bat', 'CHECK this PC.bat', 'HOW TO USE.txt') {
    Copy-Item -LiteralPath (Join-Path $sourcePath $name) -Destination $destPath -Force
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall.ps1') -Destination $destPath -Force
Set-Content -LiteralPath (Join-Path $destPath '.camrec-install') -Value 'camrec 0.1' -Encoding ASCII
if (-not $NoRegistry) {
    $key = 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\camrec'
    New-Item -Path $key -Force | Out-Null
    Set-ItemProperty -Path $key -Name DisplayName -Value 'camrec'
    Set-ItemProperty -Path $key -Name DisplayVersion -Value '0.1'
    Set-ItemProperty -Path $key -Name InstallLocation -Value $destPath
    Set-ItemProperty -Path $key -Name Publisher -Value 'camrec contributors'
    Set-ItemProperty -Path $key -Name UninstallString -Value "powershell.exe -ExecutionPolicy Bypass -File `"$destPath\uninstall.ps1`" -Destination `"$destPath`""
}
Write-Host "Installed camrec 0.1 to $destPath"
