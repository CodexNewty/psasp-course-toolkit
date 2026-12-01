@echo off
setlocal
if "%~1"=="" goto :usage
set DB=%~1
set FLAG=%~2
set TOOL=%~dp0..\..\psasp_data.py
set CSVDIR=%~dp0csv

echo === [1/5] 母线 bus ===
python "%TOOL%" bus apply "%CSVDIR%\bus.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [2/5] 交流线 acline ===
python "%TOOL%" acline apply "%CSVDIR%\acline.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [3/5] 变压器 t2w ===
python "%TOOL%" t2w apply "%CSVDIR%\t2w.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [4/5] 发电机 generat (大方式) ===
python "%TOOL%" generat apply "%CSVDIR%\generat_big.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [5/5] 负荷 load (大方式) ===
python "%TOOL%" load apply "%CSVDIR%\load_big.csv" --db "%DB%" %FLAG% || exit /b 1
endlocal
exit /b 0
:usage
echo 用法: %~nx0 ^<工程db目录^> [--yes]
echo 示例: %~nx0 "D:\Program Files (x86)\PSASP7\.program\DEMO_Grid\db"
echo 写入: %~nx0 "D:\Program Files (x86)\PSASP7\.program\DEMO_Grid\db" --yes
exit /b 1
