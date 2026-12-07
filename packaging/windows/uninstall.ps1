param([string]$Destination = 'C:\camrec', [switch]$NoRegistry)
$ErrorActionPreference = 'Stop'
$destPath = [System.IO.Path]::GetFullPath($Destination)
if ($destPath -eq [System.IO.Path]::GetPathRoot($destPath)) { throw 'Refusing a drive-root destination' }
if (Test-Path -LiteralPath $destPath) {
    if (-not (Test-Path -LiteralPath (Join-Path $destPath 'runtime\python.exe')) -or
        -not (Test-Path -LiteralPath (Join-Path $destPath '.camrec-install'))) {
        throw "Refusing to remove a folder without a camrec install marker and runtime: $destPath"
    }
    Remove-Item -LiteralPath $destPath -Recurse -Force
}
if (-not $NoRegistry) {
    Remove-Item -Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\camrec' -ErrorAction SilentlyContinue
}
