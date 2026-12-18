@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-portable.ps1"
set "siteclonerBuildResult=%ERRORLEVEL%"
echo.
if not "%siteclonerBuildResult%"=="0" (
    echo A compilacao falhou. Confira a mensagem acima.
) else (
    echo Compilacao concluida. A versao atualizada esta em SiteCloner.
)
echo.
pause
exit /b %siteclonerBuildResult%
