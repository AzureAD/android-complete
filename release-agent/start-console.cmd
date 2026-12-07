@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
  set "RELEASE_AGENT_PYTHON=%~dp0.venv\Scripts\python.exe"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\verify-env.ps1"
  if exist "%~dp0.venv\Scripts\python.exe" (
    set "RELEASE_AGENT_PYTHON=%~dp0.venv\Scripts\python.exe"
  )
)

echo Freeing port 4317 if an older console daemon is running...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort 4317 -State Listen -ErrorAction SilentlyContinue; if ($c) { foreach ($p in ($c.OwningProcess | Select-Object -Unique)) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue } }"

echo Starting Android Release Console on http://localhost:4317 ...
start "" "http://localhost:4317"
node "%~dp0console\src\server.mjs"
