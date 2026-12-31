#!/bin/bash

# Stop the local services used by start.sh / start-console.command.
# Do not source start.sh or .env.local: stopping needs no settings or credentials.
set -u
set -o pipefail

readonly SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
readonly BACKEND_PORT="${CONSOLE_BACKEND_PORT:-8787}"
readonly FRONTEND_PORT="${CONSOLE_FRONTEND_PORT:-5173}"
readonly TOY_SERVICE_PORT="${CONSOLE_TOY_SERVICE_PORT:-8000}"
readonly PORTS=("$BACKEND_PORT" "$FRONTEND_PORT" "$TOY_SERVICE_PORT")
readonly LABELS=("Console API" "Web 前端" "toy-service")

DRY_RUN=0
RESULT=0
SERVICES=""
LAUNCHERS=""

usage() {
  printf '用法：%s [--dry-run]\n' "$0"
  printf '停止当前项目的 Console API、Vite 与 toy-service；--dry-run 仅查看目标。\n'
  printf '自定义端口须与启动时的 CONSOLE_BACKEND_PORT / CONSOLE_FRONTEND_PORT / CONSOLE_TOY_SERVICE_PORT 一致。\n'
}

case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) usage >&2; exit 2 ;;
esac
if [[ $# -gt 1 ]]; then
  usage >&2
  exit 2
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  printf '停止失败：此脚本与启动器一样，仅支持 macOS。\n' >&2
  exit 1
fi

for port in "${PORTS[@]}"; do
  if ! [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] || [[ "$port" -gt 65535 ]]; then
    printf '停止失败：端口必须是 1 到 65535 之间的整数。\n' >&2
    exit 2
  fi
done
if [[ "$BACKEND_PORT" == "$FRONTEND_PORT" || "$BACKEND_PORT" == "$TOY_SERVICE_PORT" || "$FRONTEND_PORT" == "$TOY_SERVICE_PORT" ]]; then
  printf '停止失败：三个服务必须使用不同端口。\n' >&2
  exit 2
fi

process_cwd() {
  local field
  while IFS= read -r field; do
    if [[ "$field" == n* ]]; then
      printf '%s\n' "${field#n}"
      return 0
    fi
  done < <(/usr/sbin/lsof -a -p "$1" -d cwd -Fn 2>/dev/null)
  return 1
}

process_alive() {
  local state
  state="$(/bin/ps -p "$1" -o stat= 2>/dev/null)"
  [[ -n "$state" && "$state" != *Z* ]]
}

owned_by_user() {
  local uid
  uid="$(/bin/ps -p "$1" -o uid= 2>/dev/null)"
  [[ "${uid//[[:space:]]/}" == "$EUID" ]]
}

service_matches() {
  local pid="$1" kind="$2" cwd command executable
  owned_by_user "$pid" || return 1
  cwd="$(process_cwd "$pid")" || return 1
  command="$(/bin/ps -ww -p "$pid" -o command= 2>/dev/null) "
  executable="$(/bin/ps -p "$pid" -o comm= 2>/dev/null)"
  case "$kind" in
    0)
      [[ "$cwd" == "$SCRIPT_DIR" && "${executable##*/}" == [Pp]ython* && "$command" == *" -m uvicorn console.server.main:app "* ]]
      ;;
    1)
      [[ "$cwd" == "$SCRIPT_DIR/console/web" && "${executable##*/}" == node && ( "$command" == *"/node_modules/.bin/vite "* || "$command" == *"/node_modules/vite/bin/vite.js "* ) ]]
      ;;
    2)
      [[ "$cwd" == "$SCRIPT_DIR" && "${executable##*/}" == [Pp]ython* && "$command" == *" -m uvicorn toy_service.api:create_app "* ]]
      ;;
    *) return 1 ;;
  esac
}

launcher_matches() {
  local pid="$1" command executable path
  owned_by_user "$pid" || return 1
  [[ "$(process_cwd "$pid")" == "$SCRIPT_DIR" ]] || return 1
  executable="$(/bin/ps -p "$pid" -o comm= 2>/dev/null)"
  [[ "${executable##*/}" == bash ]] || return 1
  command="$(/bin/ps -ww -p "$pid" -o command= 2>/dev/null)"
  for path in "$SCRIPT_DIR/start-console.command" "./start-console.command" "start-console.command"; do
    if [[ "$command" == "$executable $path" || "$command" == "bash $path" ]]; then
      return 0
    fi
  done
  return 1
}

find_launcher() {
  local pid="$1" depth=0
  while [[ "$depth" -lt 16 ]]; do
    pid="$(/bin/ps -p "$pid" -o ppid= 2>/dev/null)"
    pid="${pid//[[:space:]]/}"
    [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || return 1
    if launcher_matches "$pid"; then
      printf '%s\n' "$pid"
      return 0
    fi
    depth=$((depth + 1))
  done
  return 1
}

printf '\nAI-SDLC Console 停止服务\n项目目录：%s\n\n' "$SCRIPT_DIR"
for kind in 0 1 2; do
  found=0
  while IFS= read -r pid; do
    [[ "$pid" =~ ^[0-9]+$ ]] || continue
    found=1
    if ! service_matches "$pid" "$kind"; then
      printf '跳过：端口 %s 的 PID %s 无法确认为当前项目的%s。\n' "${PORTS[$kind]}" "$pid" "${LABELS[$kind]}" >&2
      RESULT=1
      continue
    fi
    launcher="$(find_launcher "$pid")" || launcher=""
    SERVICES="$SERVICES $kind:$pid:$launcher"
    if [[ -n "$launcher" && " $LAUNCHERS " != *" $launcher "* ]]; then
      LAUNCHERS="$LAUNCHERS $launcher"
    fi
    printf '%s：端口 %s，PID %s%s\n' "${LABELS[$kind]}" "${PORTS[$kind]}" "$pid" "${launcher:+，启动器 PID $launcher}"
  done < <(/usr/sbin/lsof -nP -t -iTCP:"${PORTS[$kind]}" -sTCP:LISTEN 2>/dev/null | sort -u)
  if [[ "$found" == 0 ]]; then
    printf '%s：端口 %s 未运行。\n' "${LABELS[$kind]}" "${PORTS[$kind]}"
  fi
done

if [[ "$DRY_RUN" == 1 ]]; then
  printf '\n仅查看，未发送停止信号。\n'
  exit "$RESULT"
fi
if [[ -z "$SERVICES" ]]; then
  printf '\n没有需要停止的已识别服务。\n'
  exit "$RESULT"
fi

# These lists contain only validated numeric PIDs and numeric kind:PID tuples.
for pid in $LAUNCHERS; do
  if launcher_matches "$pid"; then
    kill -TERM "$pid" 2>/dev/null || true
  fi
done
for entry in $SERVICES; do
  kind="${entry%%:*}"
  rest="${entry#*:}"
  pid="${rest%%:*}"
  launcher="${rest#*:}"
  # The launcher's EXIT trap stops and reaps its children. Standalone services
  # receive TERM directly, allowing the API to shut down its worker group.
  if [[ -z "$launcher" ]] && service_matches "$pid" "$kind"; then
    kill -TERM "$pid" 2>/dev/null || true
  fi
done

for ((attempt = 0; attempt < 40; attempt++)); do
  pending=0
  for entry in $SERVICES; do
    rest="${entry#*:}"
    pid="${rest%%:*}"
    if process_alive "$pid"; then pending=1; fi
  done
  for pid in $LAUNCHERS; do
    if process_alive "$pid"; then pending=1; fi
  done
  if [[ "$pending" == 0 ]]; then
    printf '\n已停止当前项目的服务。账本、证据和沙箱均保留。\n'
    exit "$RESULT"
  fi
  sleep 0.5
done

printf '\n等待正常退出超时：仍有已识别进程未退出，请查看启动终端日志。未执行强制终止。\n' >&2
exit 1
