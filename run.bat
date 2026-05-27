@echo off
REM Launch FPS Converter GUI. PATH refresh is handled inside fps_converter.py.
cd /d "%~dp0"

where py >nul 2>&1
if %ERRORLEVEL% equ 0 (
    py -3 fps_converter.py %*
    goto end
)

where python >nul 2>&1
if %ERRORLEVEL% equ 0 (
    python fps_converter.py %*
    goto end
)

echo Python 3 was not found on PATH. Please install Python 3 (see README.md).

:end
if not "%ERRORLEVEL%"=="0" (
    echo.
    echo --- exit code: %ERRORLEVEL% ---
    pause
)
