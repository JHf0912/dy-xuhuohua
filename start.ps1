# 火花管家 - 本地启动脚本（Windows / PowerShell）
# 规则：所有缓存、临时文件、浏览器内核都放在项目目录 .cache\ 下，不写到 C 盘。
$ErrorActionPreference = 'Stop'
$root  = Split-Path -Parent $MyInvocation.MyCommand.Path
$cache = Join-Path $root '.cache'

$env:TMP                      = Join-Path $cache 'tmp'
$env:TEMP                     = $env:TMP
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $cache 'ms-playwright'
$env:PIP_CACHE_DIR            = Join-Path $cache 'pip'
$env:PYTHONUNBUFFERED         = '1'

New-Item -ItemType Directory -Force -Path $env:TMP, $env:PLAYWRIGHT_BROWSERS_PATH, $env:PIP_CACHE_DIR | Out-Null

Set-Location $root
Write-Host "[火花管家] 临时目录: $env:TMP"
Write-Host "[火花管家] 浏览器内核: $env:PLAYWRIGHT_BROWSERS_PATH"
Write-Host "[火花管家] 启动中… http://127.0.0.1:8020"
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $root 'app.py')
