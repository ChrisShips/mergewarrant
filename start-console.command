#!/bin/bash

# macOS Finder launcher for the MergeWarrant Console and toy-service demo UI.

set -u
set -o pipefail

readonly SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
readonly PIPELINE_DIR="$SCRIPT_DIR/ai-sdlc-pipeline"
readonly WEB_DIR="$SCRIPT_DIR/console/web"
readonly TOY_SERVICE_DIR="$SCRIPT_DIR/toy-service"
readonly PYTHON_BIN="$PIPELINE_DIR/.venv/bin/python"
readonly VITE_BIN="$WEB_DIR/node_modules/.bin/vite"
readonly BACKEND_PORT="${CONSOLE_BACKEND_PORT:-8787}"
readonly FRONTEND_PORT="${CONSOLE_FRONTEND_PORT:-5173}"
readonly TOY_SERVICE_PORT="${CONSOLE_TOY_SERVICE_PORT:-8000}"
readonly BACKEND_URL="http://127.0.0.1:$BACKEND_PORT"
readonly FRONTEND_URL="http://127.0.0.1:$FRONTEND_PORT"
readonly TOY_SERVICE_URL="http://127.0.0.1:$TOY_SERVICE_PORT"

BACKEND_PID=""
FRONTEND_PID=""
TOY_SERVICE_PID=""

# Finder-launched shells can have a smaller PATH than interactive terminals.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

print_error() {
  printf '\n启动失败：%s\n' "$1" >&2
  printf '修复后请重新双击 start-console.command。\n' >&2
}

stop_process() {
  local pid="$1"

  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
}

cleanup() {
  local exit_code=$?

  trap - EXIT INT TERM HUP
  if [[ -n "$BACKEND_PID" || -n "$FRONTEND_PID" || -n "$TOY_SERVICE_PID" ]]; then
    printf '\n正在停止 Console 与 toy-service...\n'
  fi
  stop_process "$FRONTEND_PID"
  stop_process "$TOY_SERVICE_PID"
  stop_process "$BACKEND_PID"
  exit "$exit_code"
}

handle_signal() {
  exit 130
}

port_is_busy() {
  /usr/sbin/lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

port_is_valid() {
  [[ "$1" =~ ^[1-9][0-9]{0,4}$ ]] && [[ "$1" -le 65535 ]]
}

wait_until_ready() {
  local url="$1"
  local label="$2"
  local pid="$3"
  local attempt=0

  while [[ "$attempt" -lt 60 ]]; do
    if /usr/bin/curl --fail --silent --max-time 1 "$url" >/dev/null 2>&1; then
      printf '✓ %s已就绪：%s\n' "$label" "$url"
      return 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" 2>/dev/null || true
      print_error "${label}进程提前退出，请查看上方日志。"
      return 1
    fi
    sleep 0.5
    attempt=$((attempt + 1))
  done

  print_error "等待${label}就绪超时：$url"
  return 1
}

trap cleanup EXIT
trap handle_signal INT TERM HUP

printf '\nMergeWarrant Console 一键启动器\n'
printf '项目目录：%s\n\n' "$SCRIPT_DIR"

if [[ "$(uname -s)" != "Darwin" ]]; then
  print_error "此启动器仅支持 macOS。"
  exit 1
fi

if ! port_is_valid "$BACKEND_PORT" || ! port_is_valid "$FRONTEND_PORT" || ! port_is_valid "$TOY_SERVICE_PORT"; then
  print_error "端口必须是 1 到 65535 之间的整数。"
  exit 1
fi

if [[ "$BACKEND_PORT" == "$FRONTEND_PORT" || "$BACKEND_PORT" == "$TOY_SERVICE_PORT" || "$FRONTEND_PORT" == "$TOY_SERVICE_PORT" ]]; then
  print_error "Console 前端、后端与 toy-service 必须使用三个不同端口。"
  exit 1
fi

if [[ ! -x "$PYTHON_BIN" ]]; then
  print_error "未找到 ${PYTHON_BIN}，请先在 ai-sdlc-pipeline/.venv 安装项目环境。"
  exit 1
fi

if ! "$PYTHON_BIN" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  print_error "Python 环境缺少 fastapi 或 uvicorn，请先安装 Console 后端依赖。"
  exit 1
fi

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  print_error "未找到 Node.js/npm，请先安装 Node.js。"
  exit 1
fi

if [[ ! -x "$VITE_BIN" ]]; then
  print_error "前端依赖尚未安装，请先运行：npm --prefix console/web install"
  exit 1
fi

if [[ ! -f "$TOY_SERVICE_DIR/src/toy_service/api.py" ]]; then
  print_error "未找到 toy-service 应用入口。"
  exit 1
fi

if port_is_busy "$BACKEND_PORT"; then
  print_error "端口 $BACKEND_PORT 已被占用，请先停止占用该端口的进程。"
  exit 1
fi

if port_is_busy "$FRONTEND_PORT"; then
  print_error "端口 $FRONTEND_PORT 已被占用，请先停止占用该端口的进程。"
  exit 1
fi

if port_is_busy "$TOY_SERVICE_PORT"; then
  print_error "端口 $TOY_SERVICE_PORT 已被占用，请先停止占用该端口的进程。"
  exit 1
fi

cd "$SCRIPT_DIR" || {
  print_error "无法进入项目目录。"
  exit 1
}

export CONSOLE_TOY_SERVICE_PORT="$TOY_SERVICE_PORT"
export CONSOLE_TOY_SERVICE_URL="$TOY_SERVICE_URL"
export CONSOLE_BACKEND_PORT="$BACKEND_PORT"
export CONSOLE_FRONTEND_PORT="$FRONTEND_PORT"

printf '正在启动 Console API...\n'
"$PYTHON_BIN" -m uvicorn console.server.main:app \
  --host 127.0.0.1 \
  --port "$BACKEND_PORT" &
BACKEND_PID=$!

printf '正在启动 toy-service 应用...\n'
"$PYTHON_BIN" -m uvicorn toy_service.api:create_app \
  --factory \
  --app-dir "$TOY_SERVICE_DIR/src" \
  --host 127.0.0.1 \
  --port "$TOY_SERVICE_PORT" &
TOY_SERVICE_PID=$!

printf '正在启动 Web 前端...\n'
(
  cd "$WEB_DIR" || exit 1
  exec "$VITE_BIN" \
    --host 127.0.0.1 \
    --port "$FRONTEND_PORT" \
    --strictPort
) &
FRONTEND_PID=$!

wait_until_ready "$BACKEND_URL/api/health" "后端" "$BACKEND_PID" || exit 1
wait_until_ready "$TOY_SERVICE_URL/health" "toy-service" "$TOY_SERVICE_PID" || exit 1
wait_until_ready "$FRONTEND_URL" "前端" "$FRONTEND_PID" || exit 1

printf '\nConsole 与 toy-service 已启动。按 Ctrl+C 可同时停止三个进程。\n'
if [[ "${CONSOLE_NO_BROWSER:-0}" != "1" ]]; then
  /usr/bin/open "$FRONTEND_URL" || printf '浏览器未能自动打开，请手动访问：%s\n' "$FRONTEND_URL"
fi

while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$FRONTEND_PID" 2>/dev/null && kill -0 "$TOY_SERVICE_PID" 2>/dev/null; do
  sleep 1
done

print_error "检测到服务意外退出，请查看上方日志。"
exit 1
