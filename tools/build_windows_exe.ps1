[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$KeepBuildArtifacts
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPath = Join-Path $ProjectRoot '.venv-build'
$PythonPath = Join-Path $VenvPath 'Scripts\python.exe'
$VendorBin = Join-Path $ProjectRoot 'vendor\ffmpeg\bin'
$DownloadRoot = Join-Path $ProjectRoot '.downloads'
$ArchivePath = Join-Path $DownloadRoot 'ffmpeg-release-essentials.zip'
$ChecksumPath = Join-Path $DownloadRoot 'ffmpeg-release-essentials.zip.sha256'
$ExtractRoot = Join-Path $DownloadRoot 'ffmpeg-extracted'
$FfmpegUrl = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
$ChecksumUrl = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip.sha256'
$ExpectedSha256 = 'db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec'
$DistributionDirectory = Join-Path $ProjectRoot 'dist'
$BuildDirectory = Join-Path $ProjectRoot 'build'
$SpecPath = Join-Path $ProjectRoot 'MP4ToMJPEG.spec'

function Write-Stage([string]$Message) {
    Write-Host "`n== $Message ==" -ForegroundColor Cyan
}

function Get-ProjectPython {
    $python = Get-Command python -ErrorAction Stop
    $major = [int](& $python.Source -c 'import sys; print(sys.version_info.major)')
    $minor = [int](& $python.Source -c 'import sys; print(sys.version_info.minor)')
    if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 10)) {
        throw "Python 3.10 or newer is required; current version: $major.$minor"
    }
    & $python.Source -c 'import tkinter'
    return $python.Source
}

function Initialize-BuildPython([string]$BasePython) {
    if (-not (Test-Path $PythonPath)) {
        Write-Stage 'Create build virtual environment'
        & $BasePython -m venv $VenvPath
    }
    & $PythonPath -m pip install --upgrade pip
    & $PythonPath -m pip install 'pyinstaller==6.21.0'
}

function Get-BundledFfmpeg {
    $ffmpegDestination = Join-Path $VendorBin 'ffmpeg.exe'
    $ffprobeDestination = Join-Path $VendorBin 'ffprobe.exe'
    if ((Test-Path $ffmpegDestination) -and (Test-Path $ffprobeDestination)) {
        Write-Host 'Bundled FFmpeg is already available.'
        return
    }

    Write-Stage 'Download and verify FFmpeg'
    New-Item -ItemType Directory -Force -Path $DownloadRoot, $VendorBin | Out-Null
    Invoke-WebRequest -Uri $FfmpegUrl -OutFile $ArchivePath
    Invoke-WebRequest -Uri $ChecksumUrl -OutFile $ChecksumPath
    $publishedChecksum = (Get-Content -Raw $ChecksumPath).Trim().Substring(0, 64).ToLowerInvariant()
    if ($publishedChecksum -ne $ExpectedSha256) {
        throw "Published FFmpeg SHA-256 differs from the pinned value: $publishedChecksum"
    }
    $actualChecksum = (Get-FileHash -Algorithm SHA256 -Path $ArchivePath).Hash.ToLowerInvariant()
    if ($actualChecksum -ne $ExpectedSha256) {
        throw "FFmpeg archive verification failed. Expected $ExpectedSha256; got $actualChecksum"
    }

    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ExtractRoot
    Expand-Archive -Path $ArchivePath -DestinationPath $ExtractRoot -Force
    $ffmpegExecutable = Get-ChildItem -Path $ExtractRoot -Filter 'ffmpeg.exe' -Recurse | Select-Object -First 1
    $ffprobeExecutable = Get-ChildItem -Path $ExtractRoot -Filter 'ffprobe.exe' -Recurse | Select-Object -First 1
    if ($null -eq $ffmpegExecutable -or $null -eq $ffprobeExecutable) {
        throw 'The FFmpeg archive did not contain both ffmpeg.exe and ffprobe.exe.'
    }
    Copy-Item -Force $ffmpegExecutable.FullName $ffmpegDestination
    Copy-Item -Force $ffprobeExecutable.FullName $ffprobeDestination
    & $ffmpegDestination -version | Select-Object -First 1
    & $ffprobeDestination -version | Select-Object -First 1
}

function Invoke-ProjectTests {
    if (-not $SkipTests) {
        Write-Stage 'Run unit tests'
        & $PythonPath -m unittest discover -s (Join-Path $ProjectRoot 'tests') -v
    }
}

function Build-Executable {
    Write-Stage 'Build windowed one-file EXE'
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $DistributionDirectory, $BuildDirectory
    Remove-Item -Force -ErrorAction SilentlyContinue $SpecPath
    Push-Location $ProjectRoot
    try {
        & $PythonPath -m PyInstaller --noconfirm --clean --onefile --windowed --name 'MP4ToMJPEG' --add-binary 'vendor\ffmpeg\bin\ffmpeg.exe;ffmpeg_bin' --add-binary 'vendor\ffmpeg\bin\ffprobe.exe;ffmpeg_bin' 'mjpeg_gui.py'
    }
    finally {
        Pop-Location
    }

    $exePath = Join-Path $DistributionDirectory 'MP4ToMJPEG.exe'
    if (-not (Test-Path $exePath)) {
        throw "Expected EXE was not created: $exePath"
    }
    $hash = (Get-FileHash -Algorithm SHA256 -Path $exePath).Hash
    Copy-Item -Force (Join-Path $ProjectRoot 'THIRD_PARTY_NOTICES.txt') (Join-Path $DistributionDirectory 'THIRD_PARTY_NOTICES.txt')
    Copy-Item -Force (Join-Path $ProjectRoot 'README.md') (Join-Path $DistributionDirectory 'README.md')
    Write-Host "`nBuild complete: $exePath" -ForegroundColor Green
    Write-Host "SHA-256: $hash"
}

$basePython = Get-ProjectPython
Initialize-BuildPython $basePython
Get-BundledFfmpeg
Invoke-ProjectTests
Build-Executable

if (-not $KeepBuildArtifacts) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $BuildDirectory
    Remove-Item -Force -ErrorAction SilentlyContinue $SpecPath
}
