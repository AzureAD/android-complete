@echo off
cd /d "%~dp0"
start "" "http://localhost:4317"
node src/server.mjs
