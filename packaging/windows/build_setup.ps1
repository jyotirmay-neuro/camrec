<# Build the in-lab Setup.exe from the already-checked portable bundle. #>
param(
    [string]$Bundle = (Join-Path $PSScriptRoot '..\..\dist\camrec'),
    [string]$Out = (Join-Path $PSScriptRoot '..\..\dist\setup'),
    [string]$Compiler = '',
    [switch]$ForDistribution
)
$ErrorActionPreference = 'Stop'
$bundlePath = [System.IO.Path]::GetFullPath($Bundle)
$outPath = [System.IO.Path]::GetFullPath($Out)
$site = Join-Path $bundlePath 'runtime\Lib\site-packages'
if (-not (Test-Path -LiteralPath (Join-Path $bundlePath 'runtime\python.exe'))) {
    throw "No camrec portable runtime found at $bundlePath"
}
if (Test-Path -LiteralPath (Join-Path $site 'pypylon')) {
    throw 'Refusing to bundle pypylon; install it on the recording PC'
}
if (Get-ChildItem -LiteralPath $site -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^(pypylon|pyspin|spinnaker)(-|\.|$)' }) {
    throw 'Refusing to bundle a proprietary camera SDK'
}
if (Test-Path -LiteralPath (Join-Path $site 'imageio_ffmpeg\binaries')) {
    throw 'Refusing to bundle the imageio-ffmpeg executable'
}
if (Get-ChildItem -LiteralPath $bundlePath -Recurse -File -Filter '*.cti' |
        Select-Object -First 1) {
    throw 'Refusing to bundle a GenTL producer'
}
if (-not $Compiler) {
    $found = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($found) { $Compiler = $found.Source }
}
if (-not $Compiler -or -not (Test-Path -LiteralPath $Compiler)) {
    throw 'Inno Setup ISCC.exe is required to build Setup.exe'
}
$innoLicence = Join-Path (Split-Path -Parent $Compiler) 'license.txt'
if (-not (Test-Path -LiteralPath $innoLicence)) { throw 'Inno Setup licence is missing' }
Copy-Item -LiteralPath $innoLicence -Destination (Join-Path $bundlePath 'THIRD_PARTY_LICENSES\Inno-Setup-LICENSE.txt') -Force
if ($ForDistribution) {
    $runtimePython = Join-Path $bundlePath 'runtime\python.exe'
    & $runtimePython (Join-Path $PSScriptRoot 'check_distribution.py') $bundlePath
    if ($LASTEXITCODE) { throw 'Public distribution evidence gate failed' }
}
New-Item -ItemType Directory -Force -Path $outPath | Out-Null
$log = Join-Path $outPath 'iscc.log'
& $Compiler "/DBundleDir=$bundlePath" "/O$outPath" (Join-Path $PSScriptRoot 'installer.iss') *> $log
if ($LASTEXITCODE) {
    Get-Content -LiteralPath $log -Tail 30 | Write-Host
    throw "Inno Setup failed with exit code $LASTEXITCODE; full log: $log"
}
$exe = Join-Path $outPath 'camrec-0.1-setup.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "Inno Setup did not produce $exe; log: $log" }
Remove-Item -LiteralPath $log
Write-Host "Built $exe"
