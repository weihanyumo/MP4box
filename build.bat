@echo off
setlocal

cd /d "%~dp0"

where pyinstaller >nul 2>nul
if errorlevel 1 (
    echo [INFO] PyInstaller not found, installing...
    pip install pyinstaller || goto :fail
)

echo [INFO] Building parseMp4.exe ...
python -m PyInstaller --onefile --noconsole --clean --noconfirm --name parseMp4 --icon icon.ico --add-data "icon.ico;." parseMp4.py || goto :fail

echo.
echo [OK] Build finished: dist\parseMp4.exe
exit /b 0

:fail
echo.
echo [ERROR] Build failed.
exit /b 1
