<# Build an independent camrec portable runtime from this repository's wheel. #>
param(
    [string]$Out = (Join-Path $PSScriptRoot '..\..\dist\camrec'),
    [string]$PyVer = '3.12',
    [switch]$NoInstaller,
    [switch]$NoZip
)
$ErrorActionPreference = 'Stop'
$repo = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$target = [System.IO.Path]::GetFullPath($Out)
if ($target -eq [System.IO.Path]::GetPathRoot($target)) { throw 'Refusing a drive-root output path' }
if (Test-Path -LiteralPath $target) {
    if (@(Get-ChildItem -LiteralPath $target -Force).Count -gt 0) {
        throw "Output already exists and is not empty: $target"
    }
}
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { throw 'uv is required to build the portable runtime' }
$buildDir = Join-Path ([System.IO.Path]::GetTempPath()) ('camrec-build-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $buildDir, $target | Out-Null
try {
    & $uv build --wheel --out-dir (Join-Path $buildDir 'wheel') $repo
    if ($LASTEXITCODE) { throw 'Wheel build failed' }
    $wheel = Get-ChildItem -LiteralPath (Join-Path $buildDir 'wheel') -Filter 'camrec-0.1-*.whl' |
        Select-Object -First 1
    if (-not $wheel) { throw 'camrec 0.1 wheel was not built' }
    & $uv python install $PyVer
    if ($LASTEXITCODE) { throw 'Python install failed' }
    $env:UV_PYTHON_PREFERENCE = 'only-managed'
    $python = (& $uv python find --system $PyVer | Select-Object -First 1).Trim()
    if (-not (Test-Path -LiteralPath $python)) { throw 'Managed Python was not found' }
    $runtime = Join-Path $target 'runtime'
    Copy-Item -LiteralPath (Split-Path -Parent $python) -Destination $runtime -Recurse
    Get-ChildItem -LiteralPath $runtime -Recurse -Filter 'EXTERNALLY-MANAGED' |
        Remove-Item -Force
    $rt = Join-Path $runtime 'python.exe'
    $site = Join-Path $runtime 'Lib\site-packages'
    & $uv pip install --python $rt --target $site $wheel.FullName 'PySide6-Essentials>=6.7'
    if ($LASTEXITCODE) { throw 'Wheel and dependencies failed to install' }
    # imageio-ffmpeg's wheel contains a GPL executable whose source is not provided by this bundle.
    # The recording PC supplies its own ffmpeg through IMAGEIO_FFMPEG_EXE or PATH.
    $bundledFfmpeg = Join-Path $site 'imageio_ffmpeg\binaries'
    if (Test-Path -LiteralPath $bundledFfmpeg) {
        Remove-Item -LiteralPath $bundledFfmpeg -Recurse -Force
    }
    if (Test-Path -LiteralPath (Join-Path $site 'pypylon')) {
        throw 'Portable build unexpectedly contains pypylon; install it on the recording PC instead'
    }
    $pth = Join-Path $runtime ('python' + ($PyVer -replace '\.', '') + '._pth')
    @('.', 'Lib', 'Lib\site-packages', 'DLLs', 'import site') |
        Set-Content -LiteralPath $pth -Encoding ASCII
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'START camrec.bat') -Destination $target
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'CHECK this PC.bat') -Destination $target
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'HOW TO USE.txt') -Destination $target
    & $rt -m camrec --version
    if ($LASTEXITCODE) { throw 'Portable camrec smoke check failed' }
    & $rt -c "import camrec.ui.app, importlib.resources as r; assert r.files('camrec').joinpath('resources/schemas').is_dir()"
    if ($LASTEXITCODE) { throw 'Portable GUI/resources import failed' }
    & $rt (Join-Path $PSScriptRoot 'generate_licenses.py') $site (Join-Path $target 'THIRD_PARTY_LICENSES')
    if ($LASTEXITCODE) { throw 'Third-party licence inventory failed' }
    if (-not $NoZip) {
        $zip = "$target.zip"
        if (Test-Path -LiteralPath $zip) { throw "Zip already exists: $zip" }
        Compress-Archive -LiteralPath $target -DestinationPath $zip -CompressionLevel Optimal
    }
    if (-not $NoInstaller) {
        Write-Host 'Run packaging/windows/install.ps1 with this bundle on the recording PC.'
    }
    Write-Host "Built camrec portable bundle: $target"
} finally {
    if (Test-Path -LiteralPath $buildDir) {
        $resolved = [System.IO.Path]::GetFullPath($buildDir)
        if (-not $resolved.StartsWith([System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath()),
                                      [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to remove build directory outside TEMP: $resolved"
        }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
