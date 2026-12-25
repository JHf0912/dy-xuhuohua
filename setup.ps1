# 火花管家 - 一次性环境安装脚本（Windows / PowerShell）
# 规则：虚拟环境在项目内 .venv\，浏览器内核与各类缓存都在 .cache\，不写 C 盘用户目录。
$ErrorActionPreference = 'Stop'
$root  = Split-Path -Parent $MyInvocation.MyCommand.Path
$cache = Join-Path $root '.cache'

$env:TMP                      = Join-Path $cache 'tmp'
$env:TEMP                     = $env:TMP
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $cache 'ms-playwright'
$env:PIP_CACHE_DIR            = Join-Path $cache 'pip'
$env:UV_CACHE_DIR             = Join-Path $cache 'uv'
$env:PYTHONUNBUFFERED         = '1'

New-Item -ItemType Directory -Force -Path $env:TMP, $env:PLAYWRIGHT_BROWSERS_PATH, $env:PIP_CACHE_DIR, $env:UV_CACHE_DIR | Out-Null
Set-Location $root

if (-not (Test-Path '.venv')) {
    Write-Host '[火花管家] 创建虚拟环境 .venv …'
    uv venv .venv --python 3.13
}
Write-Host '[火花管家] 安装 Python 依赖 …'
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

Write-Host '[火花管家] 安装 Chromium 内核到 .cache\ms-playwright …'
& .venv\Scripts\python.exe -m playwright install chromium

if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Host '[火花管家] 已从 .env.example 生成 .env，请修改 AUTH_TOKEN'
}
Write-Host '[火花管家] 安装完成。运行 .\start.ps1 启动服务。'
