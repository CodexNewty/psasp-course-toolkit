@echo off
title PSASP - 从Word提取题目参数
if "%~1"=="" goto :usage
python "%~dp0docx_to_json.py" "%~1"
echo.
pause
exit /b 0
:usage
echo 请把题目 Word 文档(.docx)直接拖到本脚本图标上松手！
echo.
pause
exit /b 1
