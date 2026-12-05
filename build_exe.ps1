param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$output = Join-Path $PSScriptRoot "dist\CubeCortexV2"
if (Test-Path -LiteralPath $output) {
    throw "A pasta $output ja existe. Mova ou renomeie o pacote anterior antes de gerar outro."
}

Push-Location $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm build_exe.spec
    if ($LASTEXITCODE -ne 0) {
        throw "O PyInstaller falhou com codigo $LASTEXITCODE."
    }
    Write-Host "Pacote criado em $output"
} finally {
    Pop-Location
}
