param()
$ErrorActionPreference = 'Stop'
$workspacePath = Split-Path -Parent $PSScriptRoot
$portable = Join-Path $workspacePath 'SiteCloner\SiteCloner.exe'
if (Test-Path -LiteralPath $portable) {
    Start-Process -FilePath $portable -WorkingDirectory (Split-Path -Parent $portable)
    exit
}
$scriptFile = Join-Path $PSScriptRoot 'sitecloner.py'
$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (Test-Path -LiteralPath $venvPython) {
    Start-Process -FilePath $venvPython -ArgumentList ('"{0}"' -f $scriptFile) -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
    exit
}
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.MessageBox]::Show(
    'Abra SiteCloner\SiteCloner.exe na pasta de aplicação. Para executar os fontes, siga o README.md do projeto.',
    'SiteCloner'
) | Out-Null
