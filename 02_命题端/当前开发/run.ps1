# 命题端本机启动脚本（Windows PowerShell）
# 用法：.\run.ps1
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"

if (-not $env:PROPOSITION_SERVICE_TOKEN) {
    $env:PROPOSITION_SERVICE_TOKEN = (python -c "import secrets; print(secrets.token_urlsafe(40))").Trim()
    Write-Host "本次服务令牌（写接口需要）：$env:PROPOSITION_SERVICE_TOKEN"
    Write-Host "该令牌只在当前终端有效，不会写入仓库。"
}
if (-not $env:CORS_ORIGINS) { $env:CORS_ORIGINS = "http://127.0.0.1:8080" }

if (-not (Test-Path "backend\bank.db")) {
    Write-Host "未发现 backend\bank.db，开始初始化并导入 1—7 级题库..."
    python scripts/bootstrap_db.py
} else {
    Write-Host "已存在 backend\bank.db。若页面无题或新增了等级，请先运行：python scripts/bootstrap_db.py"
}

Write-Host "启动后可用 python scripts/check_env.py 检查数据库与接口。"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
