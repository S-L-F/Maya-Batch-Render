@echo off
cd /d "%~dp0"

echo [INFO] Cleaning old files...
if exist ".\dist\Maya Batch_Render.exe" (
    del /f /q ".\dist\Maya Batch_Render.exe" >nul 2>&1
)

echo [INFO] Building...
python -m PyInstaller --clean Maya_Batch_Render.spec

if exist ".\dist\Maya Batch_Render.exe" (
    echo.
    echo [SUCCESS] Build complete!
    echo Output: %~dp0dist\Maya Batch_Render.exe
) else (
    echo.
    echo [ERROR] Build failed!
)

pause
