@echo off
setlocal
set "APPDIR=D:\BaiduNetdiskDownload\kxdtk"
if not exist "%APPDIR%\MemoTrace-1.0.4.exe" goto missing
if not exist "%~dp0chat.qss" goto missing
pushd "%APPDIR%" || goto missing
start "" "MemoTrace-1.0.4.exe" -stylesheet "%~dp0chat.qss"
popd
exit /b 0
:missing
echo MemoTrace-1.0.4.exe or chat.qss could not be opened.
pause
exit /b 1
