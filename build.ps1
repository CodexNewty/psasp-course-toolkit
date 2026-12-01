<#
.SYNOPSIS
    一键打包 psasp-course-toolkit v1.1.2 Windows 可执行文件（psasp-data.exe + psasp-menu.exe）
.DESCRIPTION
    产出到 release\v1.1.2\（不提交进 Git 历史），附 SHA256SUMS.txt。
    用法: powershell -ExecutionPolicy Bypass -File .\build.ps1 -Version 1.1.2
.NOTES
    原生程序（python / PyInstaller）会把进度写到 stderr，PowerShell 5.1 在
    $ErrorActionPreference="Stop" 下会把它当成终止性错误，所以这里统一走 Invoke-Native：
    执行期间临时放宽 EAP，之后按 $LASTEXITCODE 判断成败。
#>
param(
    [string]$Version = "1.1.2"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Invoke-Native {
    param(
        [string]$Name,
        [scriptblock]$Block
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Block
    }
    finally {
        $ErrorActionPreference = $prev
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Name 失败（exit=$LASTEXITCODE）"
    }
}

Write-Host "=== [0/4] 环境检查 ===" -ForegroundColor Cyan
Invoke-Native "python" { python --version 2>&1 }
Invoke-Native "PyInstaller" { python -m PyInstaller --version 2>&1 }

Write-Host "`n=== [1/4] 运行离线回归测试 ===" -ForegroundColor Cyan
Invoke-Native "回归测试" { python -m unittest discover -s tests -v 2>&1 }

Write-Host "`n=== [2/4] 打包 psasp-data.exe (命令行版) ===" -ForegroundColor Cyan
Invoke-Native "打包 psasp-data" {
    python -m PyInstaller --noconfirm --clean --onefile `
        --name psasp-data `
        --paths . `
        --hidden-import psasp_jobs `
    --hidden-import psasp_lf_jobs `
        --add-data "templates;templates" `
        psasp_data.py 2>&1
}

Write-Host "`n=== [3/4] 打包 psasp-menu.exe (交互菜单版, 零 Python 依赖) ===" -ForegroundColor Cyan
Invoke-Native "打包 psasp-menu" {
    python -m PyInstaller --noconfirm --clean --onefile --uac-admin `
        --name psasp-menu `
        --paths . `
        --hidden-import slg_layout `
        --hidden-import psasp_jobs `
    --hidden-import psasp_lf_jobs `
        --hidden-import docx_to_json `
        --hidden-import psasp_calc `
        --hidden-import docx `
        --collect-submodules docx `
        --collect-data docx `
        --exclude-module matplotlib `
        --exclude-module PIL `
        --add-data "templates;templates" `
        psasp_menu.py 2>&1
}

Write-Host "`n=== [4/4] 整理 release\v$Version 资产与 SHA256 ===" -ForegroundColor Cyan
$OutDir = Join-Path $Root "release\v$Version"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item "dist\psasp-data.exe", "dist\psasp-menu.exe" $OutDir -Force
Copy-Item "docs\极简速通操作手册（自动导入版）.md" (Join-Path $OutDir "USAGE.md") -Force

$Notes = Join-Path $Root "RELEASE_NOTES_v$Version.md"
if (Test-Path $Notes) {
    Copy-Item $Notes $OutDir -Force
}

$Hashes = Get-FileHash (Join-Path $OutDir "psasp-menu.exe"), (Join-Path $OutDir "psasp-data.exe") -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path -Leaf $_.Path)" }
$Hashes | Set-Content (Join-Path $OutDir "SHA256SUMS.txt") -Encoding ascii

Write-Host "`n[OK] 打包完成 -> $OutDir" -ForegroundColor Green
$Hashes | ForEach-Object { Write-Host "  $_" }
