@echo off
setlocal EnableExtensions EnableDelayedExpansion
REM ===========================================================================
REM  start_relay.bat - laptop RELAY mode (spec v3 P1, see tools\README.md "Connection modes")
REM
REM  Starts ONLY the web frontend (Vite, port 9500). No local backend: /api and /health
REM  are proxied to the server web, so the data path is
REM      headset (USB, adb reverse tcp:9500) - this laptop :9500 - server web :9500 - backend
REM  The headset view takes the same way: the app POSTs JPEG frames to this laptop's
REM  /m1view/frame, shown here at /m1view/stream and forwarded to the server web.
REM  Since 2026-11-26 the headset connects over USB only (Wi-Fi / LAN mode was removed),
REM  so there is no LAN beacon and no inbound firewall rule is needed.
REM  The backend and all data stay on the home server.
REM
REM  Target (first match wins):
REM      1. first argument          start_relay.bat http://nas.makurochan.com:9500
REM      2. conf.ini  [relay] target = http://...
REM      3. http://nas.makurochan.com:9500
REM
REM  Keep this file ASCII: cmd.exe reads .bat files in the console code page
REM  (GBK on the home PC, CP932 on a Japanese laptop).
REM ===========================================================================

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "WEBSITE_DIR=%SCRIPT_DIR%\CoreCode\frontend"
set "CONF_INI=%SCRIPT_DIR%\conf.ini"
set "DEFAULT_TARGET=http://nas.makurochan.com:9500"
set "WEB_PORT=9500"
set "NODE_VERSION=22.12.0"
set "NODE_PORTABLE_DIR=%LOCALAPPDATA%\Programs\node-v%NODE_VERSION%-win-x64"

REM ===================== relay target =====================
set "TARGET="
set "TARGET_SRC="
if not "%~1"=="" (
    set "TARGET=%~1"
    set "TARGET_SRC=command line"
)
REM conf.ini holds secrets: only the [relay] target value is read, nothing else is printed
if not defined TARGET if exist "%CONF_INI%" (
    for /f "usebackq delims=" %%t in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=''; foreach ($l in [IO.File]::ReadAllLines($env:CONF_INI)) { $x=$l.Trim(); if ($x -match '^\[(.+)\]$') { $s=$Matches[1].Trim().ToLower(); continue }; if ($s -eq 'relay' -and $x -match '^target\s*[=:]\s*(\S+)') { $Matches[1]; break } }" 2^>nul`) do set "TARGET=%%t"
    if defined TARGET set "TARGET_SRC=conf.ini [relay] target"
)
if not defined TARGET (
    set "TARGET=%DEFAULT_TARGET%"
    set "TARGET_SRC=default"
)
if "!TARGET:~-1!"=="/" set "TARGET=!TARGET:~0,-1!"
set "T7=!TARGET:~0,7!"
set "T8=!TARGET:~0,8!"
set "SCHEME_OK=0"
if /i "!T7!"=="http://" set "SCHEME_OK=1"
if /i "!T8!"=="https://" set "SCHEME_OK=1"
if "!SCHEME_OK!"=="0" (
    echo [ERROR] Relay target must start with http:// or https:// : !TARGET!   [from !TARGET_SRC!]
    exit /b 2
)

echo ===========================================================================
echo  M1 RELAY - web only, no local backend
echo  /api and /health on this laptop are proxied to: %TARGET%   [from %TARGET_SRC%]
echo ===========================================================================
REM Review 2026-11-26: the headset app's built-in server is BackendConfig.ServerUrl = %DEFAULT_TARGET%.
REM The app never fails over (USB only), so a relay to a DIFFERENT backend means the session's
REM data goes there; the in-VR connection panel refuses this laptop and quest.ps1 doctor warns.
if /i not "!TARGET!"=="%DEFAULT_TARGET%" (
    echo [WARN]  The relay target is not the headset's built-in server %DEFAULT_TARGET%.
    echo         Formal collection must relay to that server, or the session's data goes to another backend.
    echo         The in-VR connection panel will refuse this laptop; quest.ps1 doctor reports it.
)

REM ===================== Node.js / frontend deps =====================
if exist "%NODE_PORTABLE_DIR%\npm.cmd" set "PATH=%NODE_PORTABLE_DIR%;%PATH%"
call :check_node
if errorlevel 1 (
    REM Review 2026-11-26: no parentheses in echo text inside a block - an unescaped ")" ends the
    REM block early, and the "exit /b 1" below then ran unconditionally, so the relay never started.
    echo [ERROR] Node.js 18+ not found. Install the LTS version from https://nodejs.org - do NOT run start.bat on the laptop, it starts a local backend.
    exit /b 1
)
if not exist "%WEBSITE_DIR%\node_modules\.bin\vite.cmd" (
    echo Installing frontend dependencies - npm install ...
    pushd "%WEBSITE_DIR%"
    call npm install
    if !errorlevel! neq 0 (
        echo npm install failed, retrying with the npmmirror registry ...
        call npm install --registry=https://registry.npmmirror.com
    )
    popd
    if not exist "%WEBSITE_DIR%\node_modules\.bin\vite.cmd" (
        echo [ERROR] Frontend dependencies could not be installed. Check the network and run this again.
        exit /b 1
    )
)

REM ===================== port 9500 =====================
call :free_port %WEB_PORT%
if errorlevel 1 exit /b 1

REM ===================== server check =====================
echo.
echo Checking the server ...
where curl >nul 2>nul
if errorlevel 1 (
    echo [WARN] curl.exe not found - skipping the server check.
    goto :after_check
)
set "HC_FILE=%TEMP%\m1relay_health_%RANDOM%.txt"
set "AUTH_FILE=%TEMP%\m1relay_auth_%RANDOM%.txt"
set "HC_CODE=000"
for /f "delims=" %%c in ('curl -s -o "%HC_FILE%" -w "%%{http_code}" --noproxy "*" --connect-timeout 5 --max-time 10 "%TARGET%/health" 2^>nul') do set "HC_CODE=%%c"
if "%HC_CODE%"=="200" (
    findstr /r /c:"status.:.ok" "%HC_FILE%" >nul 2>nul
    if errorlevel 1 (
        echo [WARN]  %TARGET%/health answered HTTP 200, but not with the backend's status ok. Is the target really the M1 server web?
    ) else (
        echo [OK]    %TARGET%/health - HTTP 200, server web and backend are reachable.
    )
) else (
    if "%HC_CODE%"=="000" (
        echo [ERROR] %TARGET%/health - no connection. Check the venue network / the server address.
    ) else (
        echo [ERROR] %TARGET%/health - HTTP %HC_CODE%. The server web answered, but its backend did not.
    )
    echo         The relay starts anyway; the headset gets errors until the server is reachable.
)
set "AUTH_CODE=000"
for /f "delims=" %%c in ('curl -s -o "%AUTH_FILE%" -w "%%{http_code}" --noproxy "*" --connect-timeout 5 --max-time 10 "%TARGET%/api/auth/status" 2^>nul') do set "AUTH_CODE=%%c"
if "%AUTH_CODE%"=="200" (
    findstr /r /c:"required.:true" "%AUTH_FILE%" >nul 2>nul
    if errorlevel 1 (
        echo [WARN]  The server has NO login password: anyone who can reach port 9500 can see subject data.
        echo         For external venues set conf.ini [auth] password ON THE SERVER first.
    ) else (
        echo [OK]    Server login is enabled. Log in on this laptop at http://localhost:%WEB_PORT%
    )
) else (
    if not "%HC_CODE%"=="000" echo [WARN]  Could not read %TARGET%/api/auth/status - HTTP %AUTH_CODE%. Make sure a login password is set on the server.
)
del "%HC_FILE%" >nul 2>nul
del "%AUTH_FILE%" >nul 2>nul
:after_check

REM ===================== reminders =====================
echo.
echo Notes:
echo  * The headset connects over USB only (Wi-Fi / LAN mode was removed on 2026-11-26). Plug it into
echo    this laptop, then run this in another window and keep that window open for the whole session:
echo      powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 up
echo    No inbound firewall rule is needed: the headset reaches this web through the adb tunnel.
echo  * Headset view: shown on this laptop at http://localhost:%WEB_PORT%/m1view/stream and forwarded to the server web.
echo  * External venues: a login password MUST be set on the server, see above.
echo  * Operator page on this laptop: http://localhost:%WEB_PORT%  - log in there, same as on the server.
echo  * Keep this window open during the session. Ctrl+C stops the relay.
echo.

REM ===================== start =====================
title M1 RELAY - web %WEB_PORT% to %TARGET%
set "VITE_API_PROXY_TARGET=%TARGET%"
REM 2026-11-26: USB only, the LAN beacon (UDP 9599) is no longer enabled; clear a value inherited
REM from the parent environment
set "VITE_LAN_BEACON="
REM Review 2026-11-26: tells vite.config.js this is relay mode, so it refuses a loopback target
REM (that would store data on this laptop and /m1web.json would say relay=false)
set "M1_RELAY=1"
cd /d "%WEBSITE_DIR%"
call npm run dev
endlocal
exit /b 0

REM ===================== subroutines =====================

:check_node
REM Vite 5 needs Node 18+
where npm >nul 2>nul
if errorlevel 1 exit /b 1
set "NODE_MAJOR=0"
for /f "delims=" %%v in ('node -p "process.versions.node.split('.')[0]" 2^>nul') do set "NODE_MAJOR=%%v"
if %NODE_MAJOR% lss 18 exit /b 1
exit /b 0

:free_port
set "PORT_PID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%~1 .*LISTENING"') do set "PORT_PID=%%p"
if not defined PORT_PID exit /b 0
echo Port %~1 is already in use by PID %PORT_PID% - start.bat's frontend window, or another relay?
tasklist /fi "PID eq %PORT_PID%" /nh
choice /c YN /t 15 /d N /m "End that process and continue? N after 15 s"
if errorlevel 2 (
    echo Cancelled: close the program using port %~1 first.
    exit /b 1
)
taskkill /pid %PORT_PID% /t /f >nul
timeout /t 1 /nobreak >nul
exit /b 0
