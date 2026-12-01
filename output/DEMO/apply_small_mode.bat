@echo off
setlocal
if "%~1"=="" goto :usage
set DB=%~1
set FLAG=%~2
set TOOL=%~dp0..\..\psasp_data.py
set CSVDIR=%~dp0csv

echo === [1/2] 发电机 generat (小方式: 仅保留开机机组) ===
python "%TOOL%" generat apply "%CSVDIR%\generat_small.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [2/2] 负荷 load (小方式: 日最小负荷) ===
python "%TOOL%" load apply "%CSVDIR%\load_small.csv" --db "%DB%" %FLAG% || exit /b 1
endlocal
exit /b 0
:usage
echo 用法: %~nx0 ^<工程db目录^> [--yes]
echo 示例: %~nx0 "D:\Program Files (x86)\PSASP7\.program\DEMO_Grid\db"
echo 写入: %~nx0 "D:\Program Files (x86)\PSASP7\.program\DEMO_Grid\db" --yes
exit /b 1
