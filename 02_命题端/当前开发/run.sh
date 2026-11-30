#!/usr/bin/env bash
# 命题端本机启动脚本（macOS / Linux）
set -e
export PYTHONUTF8=1
if [ -z "${PROPOSITION_SERVICE_TOKEN:-}" ]; then
  export PROPOSITION_SERVICE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(40))')"
  echo "本次服务令牌（写接口需要）：$PROPOSITION_SERVICE_TOKEN"
  echo "该令牌只在当前终端有效，不会写入仓库。"
fi
export CORS_ORIGINS="${CORS_ORIGINS:-http://127.0.0.1:8080}"
if [ ! -f backend/bank.db ]; then
  echo "未发现 backend/bank.db，开始初始化并导入 1—7 级题库..."
  python3 scripts/bootstrap_db.py
else
  echo "已存在 backend/bank.db。若页面无题或新增了等级，请先运行：python3 scripts/bootstrap_db.py"
fi
echo "启动后可用 python3 scripts/check_env.py 检查数据库与接口。"
python3 -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
