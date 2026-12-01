<#
.SYNOPSIS
    一键打包 psasp-course-toolkit v1.1.2 Windows 可执行文件（psasp-data.exe + psasp-menu.exe）
.DESCRIPTION
    产出到 release\v1.1.2\（不提交进 Git 历史），附 SHA256SUMS.txt。
    用法: powershell -ExecutionPolicy Bypass -File .\build.ps1
#>
param(
    [string]$Version = "1.1.2"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Write-Host "=== [1/4] 运行离线回归测试 ===" -ForegroundColor Cyan
python -m unittest discover -s tests -v

Write-Host "`n=== [2/4] 打包 psasp-data.exe (命令行版) ===" -ForegroundColor Cyan
pyinstaller --noconfirm --clean --onefile `
    --name psasp-data `
    --paths . `
    --hidden-import psasp_jobs `
    --add-data "templates;templates" `
    psasp_data.py

Write-Host "`n=== [3/4] 打包 psasp-menu.exe (交互菜单版, 零 Python 依赖) ===" -ForegroundColor Cyan
pyinstaller --noconfirm --clean --onefile --uac-admin `
    --name psasp-menu `
    --paths . `
    --hidden-import slg_layout `
    --hidden-import psasp_jobs `
    --hidden-import docx_to_json `
    --hidden-import psasp_calc `
    --hidden-import docx `
    --exclude-module matplotlib `
    --add-data "templates;templates" `
    psasp_menu.py

Write-Host "`n=== [4/4] 整理 release\v$Version 资产与 SHA256 ===" -ForegroundColor Cyan
$OutDir = Join-Path $Root "release\v$Version"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item "dist\psasp-data.exe", "dist\psasp-menu.exe" $OutDir -Force
Copy-Item "docs\极简速通操作手册（自动导入版）.md" (Join-Path $OutDir "USAGE.md") -Force

$Hashes = Get-FileHash (Join-Path $OutDir "psasp-menu.exe"), (Join-Path $OutDir "psasp-data.exe") -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path -Leaf $_.Path)" }
$Hashes | Set-Content (Join-Path $OutDir "SHA256SUMS.txt") -Encoding ascii

Write-Host "`n[OK] 打包完成 -> $OutDir" -ForegroundColor Green
$Hashes | ForEach-Object { Write-Host "  $_" }
