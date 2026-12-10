# PowerShell 快速启动脚本（Windows）
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

Write-Host "DailyPaper 快速启动" -ForegroundColor Green
Write-Host ""

$basePython = if ($env:DAILYPAPER_PYTHON) { $env:DAILYPAPER_PYTHON } else { "python" }
$pythonVersion = & $basePython --version 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "未找到可用的 Python，请先安装" -ForegroundColor Red
    exit $LASTEXITCODE
}
Write-Host "Python 已就绪: $pythonVersion" -ForegroundColor Green

$venvDir = if ($env:DAILYPAPER_VENV_DIR) {
    $env:DAILYPAPER_VENV_DIR
} elseif (Test-Path ".venv\Scripts\python.exe") {
    ".venv"
} elseif (Test-Path "venv\Scripts\python.exe") {
    "venv"
} else {
    ".venv"
}

$venvPython = if ($env:DAILYPAPER_VENV_PYTHON) {
    $env:DAILYPAPER_VENV_PYTHON
} elseif ($IsLinux -or $IsMacOS) {
    Join-Path $venvDir "bin/python"
} else {
    Join-Path $venvDir "Scripts\python.exe"
}
if (-not (Test-Path $venvPython)) {
    Write-Host "创建虚拟环境 ($venvDir)..." -ForegroundColor Yellow
    & $basePython -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if ($env:DAILYPAPER_SKIP_INSTALL -ne "1") {
    Write-Host "安装项目与开发依赖..." -ForegroundColor Yellow
    $pipArgs = if ($env:DAILYPAPER_PIP_ARGS) { $env:DAILYPAPER_PIP_ARGS.Split(" ") } else { @("-e", ".[dev]") }
    & $venvPython -m pip install @pipArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host "依赖安装失败 (exit $LASTEXITCODE)" -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

Write-Host ""
Write-Host "运行回归测试..." -ForegroundColor Yellow
$pytestArgs = if ($env:DAILYPAPER_PYTEST_ARGS) { $env:DAILYPAPER_PYTEST_ARGS.Split(" ") } else { @("-q") }
& $venvPython -m pytest @pytestArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "测试未通过 (exit $LASTEXITCODE)" -ForegroundColor Red
    exit $LASTEXITCODE
}

if ($env:DAILYPAPER_SKIP_BUILD -ne "1") {
    Write-Host "构建静态网页..." -ForegroundColor Yellow
    & $venvPython scripts/generate_html.py
    if ($LASTEXITCODE -ne 0) {
        Write-Host "静态网页构建失败 (exit $LASTEXITCODE)" -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

Write-Host ""
Write-Host "完成！在浏览器中打开 docs\index.html 查看效果" -ForegroundColor Cyan
exit 0
