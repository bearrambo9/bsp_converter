@echo off
rem bsp_converter: double-click it, or drag one or more .bsp files onto it.
rem Owner only: bsp_converter.bat --setup-publishing  (saves the Open Cloud key for mesh publishing)
rem Every run first checks what this PC has: Python 3.8+, pip, numpy, Pillow, scipy (required); git and the Studio
rem plugin (optional). Missing Python or pip: get Python from python.org (tick pip + Add to PATH); missing packages
rem can be installed here.
setlocal
set "MISSING_REQ="
echo [bsp_converter] checking what you have installed...
echo.

rem ---- Python
call :findpy
if not defined PY (
    echo   [ ] Python 3.8 or newer ........ NOT FOUND  ^(required^)
    echo.
    echo [bsp_converter] You need Python to run the converter. Download it from https://www.python.org/downloads/
    echo                 In the installer, make sure these are ticked:
    echo                   - "pip"                          ^(installs the converter's packages^)
    echo                   - "Add python.exe to PATH"       ^(lets bsp_converter.bat find Python^)
    echo                 Then run bsp_converter.bat again.
    pause
    exit /b 1
)
for /f "delims=" %%V in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%V"
echo   [x] Python ...................... %PYVER%

rem ---- pip
%PY% -m pip --version >nul 2>nul
if errorlevel 1 (
    echo   [ ] pip ......................... NOT FOUND  ^(required, installs the packages below^)
    set "MISSING_REQ=1"
    set "NEED_PIP=1"
) else (
    echo   [x] pip ......................... found
)

rem ---- Python packages (src\requirements.txt)
set "NEED_PKGS="
call :pkg numpy numpy
call :pkg Pillow PIL
call :pkg scipy scipy

rem ---- optional
where git >nul 2>nul
if errorlevel 1 (
    echo   [ ] git ......................... not found  ^(optional: automatic updates^) https://git-scm.com/download/win
) else (
    echo   [x] git ......................... found  ^(automatic updates on^)
)
if exist "%LOCALAPPDATA%\Roblox\Plugins\BspImporter.rbxmx" (
    echo   [x] Roblox Studio plugin ........ installed
) else (
    echo   [ ] Roblox Studio plugin ........ not installed  ^(optional: the converter offers to install it^)
)
echo.

rem ---- fix what is missing
if defined NEED_PIP (
    echo [bsp_converter] pip is missing. Run the Python installer from https://www.python.org/downloads/ again
    echo                 ^(or "Modify" in Windows' Apps list^), tick "pip", then run bsp_converter.bat again.
    pause
    exit /b 1
)
if defined NEED_PKGS (
    echo [bsp_converter] missing Python packages:%NEED_PKGS%
    choice /c yn /m "[bsp_converter] install them now"
    if errorlevel 2 (
        echo [bsp_converter] The converter needs them. Install later with:  %PY% -m pip install --user%NEED_PKGS%
        pause
        exit /b 1
    )
    %PY% -m pip install --user%NEED_PKGS%
    if errorlevel 1 (
        echo [bsp_converter] pip failed ^(see above^). Check your internet connection and try again.
        pause
        exit /b 1
    )
    echo.
)

%PY% "%~dp0files\src\bsp_converter.py" %*
exit /b %errorlevel%

rem ---- helpers
:findpy
set "PY="
where py >nul 2>nul && (py -3 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul && set "PY=py -3")
if defined PY exit /b 0
where python >nul 2>nul && (python -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul && set "PY=python")
exit /b 0

rem :pkg <pip name> <import name>
:pkg
%PY% -c "import %2" >nul 2>nul
if errorlevel 1 (
    echo   [ ] %1 ....................... NOT FOUND  ^(required^)
    set "NEED_PKGS=%NEED_PKGS% %1"
) else (
    echo   [x] %1 ....................... found
)
exit /b 0
