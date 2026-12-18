param()
$ErrorActionPreference = 'Stop'
$workspacePath = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'SiteCloner.spec'))) { throw 'Execute o script na pasta do código-fonte.' }
$env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot 'build\pyinstaller-cache'
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Crie o ambiente Python de desenvolvimento conforme o README.md.'
}
& $pythonPath -m PyInstaller (Join-Path $PSScriptRoot 'SiteCloner.spec') --noconfirm --distpath $workspacePath --workpath (Join-Path $PSScriptRoot 'build')
if ($LASTEXITCODE -ne 0) {
    throw 'A compilação da aplicação falhou.'
}
Write-Output ('Aplicação pronta em: ' + (Join-Path $workspacePath 'SiteCloner'))
