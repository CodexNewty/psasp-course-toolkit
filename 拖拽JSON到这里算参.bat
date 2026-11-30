@echo off
title PSASP - 自动算参与导出CSV
if "%~1"=="" goto :usage
python "%~dp0psasp_calc.py" "%~1"
echo.
pause
exit /b 0
:usage
echo 请把题目 JSON 文件(例如 cases\case_DEMO.json)直接拖到本脚本图标上松手！
echo.
pause
exit /b 1
