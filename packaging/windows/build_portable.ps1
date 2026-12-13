<# Build a local evaluation bundle from a pinned, camera-SDK-free dependency set.
   -Public removes redistributable-sensitive executables. A human licence review
   is still required before publication; check_distribution.py is the release gate. #>
param(
    [string]$Out = (Join-Path $PSScriptRoot '..\..\dist\camrec'),
    [switch]$NoInstaller,
    [switch]$NoZip,
    [switch]$Public
)
$ErrorActionPreference = 'Stop'
$repo = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$outPath = [System.IO.Path]::GetFullPath($Out)
if ($outPath -eq [System.IO.Path]::GetPathRoot($outPath)) { throw 'Refusing a drive-root output path' }
if (Test-Path -LiteralPath $outPath) { throw "Output already exists: $outPath" }
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) { throw 'Install uv to build the evaluation bundle' }
$builder = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $builder)) { throw 'Create the project .venv first' }
$lock = Join-Path $repo 'requirements-lock\windows-py312.txt'
& $builder -c "from camrec.tools.licence_gate import scan_lockfile; from pathlib import Path; r=scan_lockfile(Path(r'$lock')); print(r.message); raise SystemExit(0 if r.ok else 1)"
if ($LASTEXITCODE) { throw 'Dependency lock failed the package gate' }
$base = (& $builder -c 'import sys; print(sys.base_prefix)' | Select-Object -Last 1).Trim()
if (-not (Test-Path -LiteralPath (Join-Path $base 'python.exe'))) { throw 'Managed CPython base is unavailable' }
New-Item -ItemType Directory -Force -Path $outPath | Out-Null
$runtime = Join-Path $outPath 'runtime'
Copy-Item -LiteralPath $base -Destination $runtime -Recurse
$python = Join-Path $runtime 'python.exe'
$site = Join-Path $runtime 'Lib\site-packages'
Get-ChildItem -LiteralPath $runtime -Recurse -Filter 'EXTERNALLY-MANAGED' |
    Remove-Item -Force
& $uv.Source pip install --python $python --target $site -r $lock
if ($LASTEXITCODE) { throw 'Runtime dependency installation failed' }
& $uv.Source pip install --python $python --target $site --no-deps $repo
if ($LASTEXITCODE) { throw 'camrec installation failed' }
$binaryDir = Join-Path $site 'imageio_ffmpeg\binaries'
if (Test-Path -LiteralPath $binaryDir) {
    $resolved = [System.IO.Path]::GetFullPath($binaryDir)
    if (-not $resolved.StartsWith($outPath + [System.IO.Path]::DirectorySeparatorChar,
                                  [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe binary path' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
if (Test-Path -LiteralPath (Join-Path $site 'pypylon')) { throw 'pypylon unexpectedly bundled' }
$pth = Join-Path $runtime 'python312._pth'
@('.', 'Lib', 'Lib\site-packages', 'DLLs', 'import site') |
    Set-Content -LiteralPath $pth -Encoding ASCII
& $python -m camrec --version
if ($LASTEXITCODE) { throw 'Portable camrec smoke check failed' }
& $python -c "import camrec.ui.app, importlib.resources as r; assert r.files('camrec').joinpath('resources/schemas').is_dir()"
if ($LASTEXITCODE) { throw 'Portable GUI/resources import failed' }
foreach ($name in 'START camrec.bat', 'CHECK this PC.bat', 'HOW TO USE.txt') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $outPath
}
Copy-Item -LiteralPath (Join-Path $repo 'LICENSE') -Destination $outPath
Copy-Item -LiteralPath (Join-Path $repo 'docs\EXTERNAL_SOFTWARE.md') -Destination (Join-Path $outPath 'EXTERNAL SOFTWARE.md')
Set-Content -LiteralPath (Join-Path $outPath 'portable.txt') -Value 'camrec 0.1' -Encoding ASCII
$licences = Join-Path $outPath 'THIRD_PARTY_LICENSES'
& $python (Join-Path $PSScriptRoot 'generate_licenses.py') $site $licences
if ($LASTEXITCODE) { throw 'Licence inventory failed' }
Copy-Item -LiteralPath (Join-Path $base 'LICENSE.txt') -Destination (Join-Path $licences 'CPYTHON-LICENSE.txt')
if (Get-ChildItem -LiteralPath $outPath -Recurse -File -Filter '*.cti' | Select-Object -First 1) {
    throw 'GenTL producer found in bundle'
}
if ($Public) {
    & $python (Join-Path $PSScriptRoot 'check_distribution.py') $outPath
    if ($LASTEXITCODE) { throw 'Public distribution evidence gate failed' }
}
if (-not $NoZip -and -not $NoInstaller) {
    $zip = "$outPath.zip"
    if (Test-Path -LiteralPath $zip) { throw "Zip already exists: $zip" }
    Compress-Archive -LiteralPath $outPath -DestinationPath $zip -CompressionLevel Optimal
}
if (-not $NoInstaller) {
    & (Join-Path $PSScriptRoot 'build_setup.ps1') -Bundle $outPath -ForDistribution:$Public
    if ($LASTEXITCODE) { throw 'Setup build failed' }
}
Write-Host "Built evaluation bundle at $outPath; review THIRD_PARTY_LICENSES before distribution"
