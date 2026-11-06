@echo off
rem NetPicker 一键启动（无控制台窗口）
setlocal
if exist "C:\Python312\pythonw.exe" (
    start "" "C:\Python312\pythonw.exe" "%~dp0main.py"
) else (
    start "" pythonw "%~dp0main.py"
)
endlocal
