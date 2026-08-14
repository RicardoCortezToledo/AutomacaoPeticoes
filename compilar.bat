@echo off
cd /d "%~dp0"

py -3.14 -m PyInstaller --onefile --noconsole --icon="imagens/logo.ico" --hidden-import=win32timezone AutomacaoPeticoesGoogleDrive.py
if errorlevel 1 (
    echo.
    echo Falha na compilacao - dist\ nao foi atualizada.
    pause
    exit /b 1
)

echo.
echo Copiando imagens/credenciais/catalogos para dist\...
xcopy /E /I /Y "imagens" "dist\imagens" >nul
if not exist "dist\credentials" mkdir "dist\credentials"
copy /Y "credentials\drive_config.json" "dist\credentials\drive_config.json" >nul
if exist "credentials\configuracoes.json" copy /Y "credentials\configuracoes.json" "dist\credentials\configuracoes.json" >nul
if exist "credentials\telegram_config.json" copy /Y "credentials\telegram_config.json" "dist\credentials\telegram_config.json" >nul
if exist "credentials\tokens_certificados.json" copy /Y "credentials\tokens_certificados.json" "dist\credentials\tokens_certificados.json" >nul
copy /Y "credentials\client_secret_licenca.json" "dist\credentials\client_secret_licenca.json" >nul
copy /Y "tj_catalog.json" "dist\tj_catalog.json" >nul
xcopy /E /I /Y "comarcas_pje" "dist\comarcas_pje" >nul

echo.
echo Pronto! dist\ tem tudo, EXCETO client_secret.json (cole a mao em dist\credentials\).
pause
