#!/usr/bin/env bash
# 火花管家 dy-xuhuohua · Linux 启动脚本
#
# 用法：
#   ./start.sh                 无头浏览器（默认，服务器推荐）
#   ./start.sh --headed        有头浏览器（需要桌面 DISPLAY，或已安装 xvfb）
#   ./start.sh --headless      显式无头
#   ./start.sh --port 8020 --host 0.0.0.0
#
# 首次运行会自动创建 .venv、安装依赖和 Chromium 内核（都在项目目录内）。
set -euo pipefail

cd "$(dirname "$0")"
ROOT="$PWD"

MODE="headless"
PORT_ARG=""
HOST_ARG=""

usage() {
  cat <<'EOF'
用法: ./start.sh [--headed|--headless] [--port N] [--host IP]
  --headed, -H    有头浏览器（可见窗口；服务器需 xvfb 或 DISPLAY）
  --headless, -L  无头浏览器（默认，无界面，服务器推荐）
  --port N        监听端口（默认读 .env 的 PORT，否则 8020）
  --host IP       监听地址（默认 0.0.0.0）
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --headed|-H|--headful) MODE="headed" ;;
    --headless|-L)         MODE="headless" ;;
    --port)   PORT_ARG="${2:?--port 需要一个端口}"; shift ;;
    --host)   HOST_ARG="${2:?--host 需要一个地址}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1"; usage; exit 1 ;;
  esac
  shift
done

# ---- 1. 所有缓存/临时文件都落在项目目录内 ----
mkdir -p "$ROOT/.cache/tmp" "$ROOT/.cache/ms-playwright" "$ROOT/.cache/pip"
export TMPDIR="$ROOT/.cache/tmp"
export PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright"
export PIP_CACHE_DIR="$ROOT/.cache/pip"
export PYTHONUNBUFFERED=1
export TZ="${TZ:-Asia/Shanghai}"
[ -n "$PORT_ARG" ] && export PORT="$PORT_ARG"
[ -n "$HOST_ARG" ] && export HOST="$HOST_ARG"

# ---- 2. 建虚拟环境 + 装依赖 ----
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "[火花管家] 未找到 .venv，开始创建虚拟环境（首次会慢几分钟）…"
  python3 -m venv "$ROOT/.venv"
fi

# 有的系统没装 python3-venv，建出来的 .venv 里没有 pip → 先试着 ensurepip 修一下
if ! "$ROOT/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
  echo "[火花管家] .venv 里没有 pip，尝试修复（ensurepip）…"
  "$ROOT/.venv/bin/python" -m ensurepip --upgrade >/dev/null 2>&1 || true
fi
if ! "$ROOT/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
  echo "[火花管家] .venv 里没有 pip。请先安装 venv 支持，再删掉 .venv 重新运行："
  echo "           sudo apt install -y python3-venv python3-pip"
  echo "           rm -rf $ROOT/.venv && ./start.sh --headless"
  exit 1
fi

# 虚拟环境在、但依赖没装（比如上次安装中断）→ 补装
if ! "$ROOT/.venv/bin/python" -c "import fastapi, uvicorn, playwright, apscheduler, dotenv, pydantic, requests" >/dev/null 2>&1; then
  echo "[火花管家] 安装 Python 依赖到 .venv …"
  "$ROOT/.venv/bin/python" -m pip install -q --upgrade pip
  "$ROOT/.venv/bin/python" -m pip install -q -r "$ROOT/requirements.txt" || {
    echo "[火花管家] 依赖安装失败，可手动重试：$ROOT/.venv/bin/python -m pip install -r $ROOT/requirements.txt"
    exit 1
  }
fi

# ---- 3. 首次运行：装 Chromium 内核 ----
if [ ! -d "$ROOT/.cache/ms-playwright" ] || [ -z "$(ls -A "$ROOT/.cache/ms-playwright" 2>/dev/null)" ]; then
  echo "[火花管家] 安装 Chromium 内核到 .cache/ms-playwright …"
  "$ROOT/.venv/bin/python" -m playwright install chromium || {
    echo "[火花管家] Chromium 安装失败，可先执行："
    echo "           sudo $ROOT/.venv/bin/python -m playwright install-deps chromium"
    exit 1
  }
fi

# ---- 4. 首次运行：生成 .env（带随机令牌）----
if [ ! -f "$ROOT/.env" ]; then
  TOKEN="$("$ROOT/.venv/bin/python" -c 'import secrets; print("dyxhh_" + secrets.token_urlsafe(24))')"
  cat > "$ROOT/.env" <<EOF
PORT=8020
HOST=0.0.0.0
AUTH_TOKEN=$TOKEN
TZ=Asia/Shanghai
HEADLESS=1
EOF
  echo "[火花管家] 已生成 .env，控制台访问令牌（请记好）：$TOKEN"
fi

# ---- 5. 无头 / 有头 ----
if [ "$MODE" = "headed" ]; then
  export HEADLESS=0
  if [ -z "${DISPLAY:-}" ]; then
    if command -v xvfb-run >/dev/null 2>&1; then
      echo "[火花管家] 有头模式：用 xvfb-run 提供虚拟显示（1280x800）"
      exec xvfb-run -a --server-args="-screen 0 1280x800x24" "$ROOT/.venv/bin/python" app.py
    fi
    echo "[火花管家] 有头模式需要图形环境：请先装 xvfb —— sudo apt install -y xvfb"
    echo "           或者改用无头模式：./start.sh --headless"
    exit 1
  fi
  echo "[火花管家] 有头模式：使用现有 DISPLAY=$DISPLAY"
  exec "$ROOT/.venv/bin/python" app.py
else
  export HEADLESS=1
  echo "[火花管家] 无头模式（服务器推荐），启动中…"
  exec "$ROOT/.venv/bin/python" app.py
fi
