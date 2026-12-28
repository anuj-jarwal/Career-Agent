@echo off
rem MongoDB for Career Agent: mongodb connect ^| status ^| check ^| sync ^| restore
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\mongodb.ps1" %*
