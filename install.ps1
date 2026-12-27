# Instala Flock para tu usuario y abre el asistente.
#   .\install.ps1            instala y configura
#   .\install.ps1 -NoSetup   solo instala
param([switch]$NoSetup)
$ErrorActionPreference = "Stop"
$source = $PSScriptRoot

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Falta Git. Instalalo con: winget install Git.Git" }

$bin = Join-Path $env:USERPROFILE ".local\bin"
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv tool install --force --reinstall --quiet $source
    if ($LASTEXITCODE) { throw "uv no pudo instalar Flock" }
    $bin = (& uv tool dir --bin).Trim()
} else {
    $python = $null
    foreach ($candidate in @(@("py", "-3"), @("python"), @("python3"))) {
        $exe = $candidate[0]; $rest = @($candidate | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        & $exe @rest -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null
        if ($LASTEXITCODE -eq 0) { $python = $candidate; break }
    }
    if (-not $python) { throw "Falta Python 3.11 o posterior. Instalalo con: winget install Python.Python.3.12" }
    $venv = Join-Path $env:USERPROFILE ".flock\venv"
    $exe = $python[0]; $rest = @($python | Select-Object -Skip 1)
    & $exe @rest -I -m venv --clear $venv
    & "$venv\Scripts\python.exe" -I -m pip install --quiet --disable-pip-version-check $source
    if ($LASTEXITCODE) { throw "pip no pudo instalar Flock" }
    New-Item -ItemType Directory $bin -Force | Out-Null
    Set-Content (Join-Path $bin "flk.cmd") "@`"$venv\Scripts\python.exe`" -I -m flock %*" -Encoding ascii
}

if (($env:PATH -split ";") -notcontains $bin) {
    $saved = [Environment]::GetEnvironmentVariable("Path", "User")
    if (($saved -split ";") -notcontains $bin) { [Environment]::SetEnvironmentVariable("Path", "$saved;$bin".TrimStart(";"), "User") }
    $env:PATH = "$env:PATH;$bin"
    Write-Host "He anadido $bin a tu PATH. Las terminales ya abiertas no lo veran."
}
& flk --version
if (-not $NoSetup) { & flk config }
