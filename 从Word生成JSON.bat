@echo off
chcp 936 >nul
title PSASP - 从题目 Word 一键算参
if "%~1"=="" goto usage
if exist "%~dp0psasp-menu.exe" (
  start "" "%~dp0psasp-menu.exe" "%~1"
  exit /b 0
)
python "%~dp0docx_to_json.py" "%~1"
echo.
pause
exit /b 0
:usage
echo 把题目 Word 文档(.docx)直接拖到本脚本图标上松手即可。
echo 会调用同目录的 psasp-menu.exe（不需要装 Python）；没找到 exe 时退回 python。
echo.
pause
exit /b 1
