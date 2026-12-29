# Build offline from the prepared local environment. Windows PowerShell 5.1 or newer.
[CmdletBinding()]
param([switch]$OneFile)
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$python = Join-Path $root '.venv\Scripts\python.exe'
$spec = Join-Path $root 'OTORA.spec'

foreach ($file in @($python, $spec, (Join-Path $root 'otoraw.py'), (Join-Path $root 'ui\app.ico'),
                    (Join-Path $root 'ui\tray-dark.png'), (Join-Path $root 'ui\tray-light.png'),
                    (Join-Path $root 'licenses\urktv-align-cmn\NOTICE'),
                    (Join-Path $root 'licenses\urktv-align-cmn\LICENSE'),
                    (Join-Path $root 'licenses\onnxruntime\LICENSE'),
                    (Join-Path $root 'licenses\onnxruntime\ThirdPartyNotices.txt'),
                    (Join-Path $root 'licenses\flatbuffers\LICENSE'),
                    (Join-Path $root 'licenses\protobuf\LICENSE'),
                    (Join-Path $root 'licenses\ctranslate2\LICENSE'),
                    (Join-Path $root 'licenses\ctranslate2\intel-openmp\LICENSE.txt'),
                    (Join-Path $root 'licenses\ctranslate2\intel-openmp\third-party-programs.txt'),
                    (Join-Path $root 'licenses\sentencepiece\LICENSE'),
                    (Join-Path $root 'licenses\pyyaml\LICENSE'),
                    (Join-Path $root 'licenses\NOTICE.md'))) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing file: $file" }
}

& $python -c "import sys, platform; assert sys.platform == 'win32' and sys.version_info[:2] == (3,11) and platform.machine().lower() == 'amd64' and sys.maxsize > 2**32, 'Use CPython 3.11 x64 on Windows.'"
if ($LASTEXITCODE -ne 0) { throw 'Wrong Python environment.' }
& $python -m pip --disable-pip-version-check check
if ($LASTEXITCODE -ne 0) { throw 'The local Python environment has broken dependencies.' }
& $python -c "import onnxruntime as ort; assert ort.__version__ == '1.32.0' and 'CPUExecutionProvider' in ort.get_available_providers()"
if ($LASTEXITCODE -ne 0) { throw 'Install the pinned CPU runtime from requirements.txt before building.' }
& $python -B -I -c "import sys, yaml; sys.path.insert(0, sys.argv[1]); from otoraw import verify_translation_runtime; assert yaml.__version__ == '6.0.5'; verify_translation_runtime()" $root
if ($LASTEXITCODE -ne 0) { throw 'Install the pinned CTranslate2, SentencePiece and PyYAML dependencies from requirements.txt before building.' }

function Assert-OTORAOutputPath([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith(($root + '\'), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Output is outside the project: $full"
    }
    if (Test-Path -LiteralPath $full) {
        $item = Get-Item -LiteralPath $full -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "Expected an ordinary directory: $full"
        }
    }
}

$output = Join-Path $root 'dist'
$work = Join-Path $root 'build'
$target = Join-Path $output 'OTORA'
$id = [Guid]::NewGuid().ToString('N').Substring(0, 12)
$stage = Join-Path $work ("stage-" + $id)
$candidate = Join-Path $stage 'OTORA'
$previous = Join-Path $work ("previous-" + $id)
foreach ($path in @($output, $work, $target, $stage, $candidate, $previous)) {
    Assert-OTORAOutputPath $path
}
if ((Test-Path -LiteralPath $stage) -or (Test-Path -LiteralPath $previous)) { throw 'Output collision.' }
if ((Test-Path -LiteralPath $target) -and -not (Test-Path -LiteralPath (Join-Path $target 'OTORA.exe') -PathType Leaf)) {
    throw "Refusing to replace an unrelated directory: $target"
}

# PyInstaller only sees a new, private output path. No recursive clean is needed.
if ($OneFile) {
    $standalone = Join-Path $stage 'OTORA.exe'
    $published = Join-Path $output 'OTORA.exe'
    if (Test-Path -LiteralPath $published) {
        $file = Get-Item -LiteralPath $published -Force
        if ($file.PSIsContainer -or ($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "Not a regular executable: $published"
        }
    }
    & $python -m PyInstaller --distpath $stage --workpath (Join-Path $stage 'work') $spec -- --onefile
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE." }
    & $python (Join-Path $root 'tools\verify_release.py') $standalone
    if ($LASTEXITCODE -ne 0) { throw 'Standalone executable failed archive verification.' }
    [void][System.IO.Directory]::CreateDirectory($output)
    if (Test-Path -LiteralPath $published) {
        [System.IO.File]::Replace($standalone, $published, "$previous.exe")
    } else {
        [System.IO.File]::Move($standalone, $published)
    }
    Write-Host "Ready: $published"
    return
}
& $python -m PyInstaller --distpath $stage --workpath $work $spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE." }
Assert-OTORAOutputPath $candidate
foreach ($relative in @('OTORA.exe', '_internal\ui\app.ico', '_internal\licenses\NOTICE.md',
        '_internal\ui\tray-dark.png', '_internal\ui\tray-light.png',
        '_internal\webview\lib\Microsoft.Web.WebView2.Core.dll',
        '_internal\webview\lib\runtimes\win-x64\native\WebView2Loader.dll',
        '_internal\pythonnet\runtime\Python.Runtime.dll',
        '_internal\onnxruntime\capi\onnxruntime_pybind11_state.pyd',
        '_internal\onnxruntime\capi\onnxruntime_providers_shared.dll',
        '_internal\ctranslate2\_ext.cp311-win_amd64.pyd',
        '_internal\ctranslate2\ctranslate2.dll',
        '_internal\ctranslate2\libiomp5md.dll',
        '_internal\sentencepiece\_sentencepiece.cp311-win_amd64.pyd',
        '_internal\_sounddevice_data\portaudio-binaries\libportaudio64bit.dll',
        '_internal\winrt\windows\media\playback\_table.pywinrt')) {
    if (-not (Test-Path -LiteralPath (Join-Path $candidate $relative) -PathType Leaf)) {
        throw "Incomplete build, missing $relative in $candidate"
    }
}
if (-not (Get-ChildItem -LiteralPath (Join-Path $candidate '_internal\av.libs') -Filter 'avcodec-*.dll' -File)) {
    throw 'Missing FFmpeg codec library.'
}
foreach ($pattern in @('msvcp140-*.dll', 'vcomp140-*.dll')) {
    if (-not (Get-ChildItem -LiteralPath (Join-Path $candidate '_internal\sentencepiece.libs') -Filter $pattern -File)) {
        throw "Missing SentencePiece runtime library: $pattern"
    }
}
[void][System.IO.Directory]::CreateDirectory($output)
if (Test-Path -LiteralPath $target) {
    Move-Item -LiteralPath $target -Destination $previous
    Write-Host "Previous build retained at $previous"
}
try {
    Move-Item -LiteralPath $candidate -Destination $target
} catch {
    if ((Test-Path -LiteralPath $previous) -and -not (Test-Path -LiteralPath $target)) {
        Move-Item -LiteralPath $previous -Destination $target
    }
    throw
}
Write-Host "Ready: $target\OTORA.exe"
