#!/bin/zsh

# Start, stop, restart, or inspect the local Periodical study workbench.
# CLI:
#   ./精读工作台.command start
#   ./精读工作台.command stop
#   ./精读工作台.command restart
#   ./精读工作台.command status
#
# Optional environment variables:
#   WORKBENCH_HOST=127.0.0.1
#   WORKBENCH_PORT=8765
#   PYTHON_BIN=python3
#   OPEN_BROWSER=0

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVER_SCRIPT="$SCRIPT_DIR/study_workbench/server.py"
LAUNCHER_SCRIPT="$SCRIPT_DIR/study_workbench/launch_server.py"
RUN_DIR="$SCRIPT_DIR/data/run"
PID_FILE="$RUN_DIR/workbench.pid"
LOG_FILE="$RUN_DIR/workbench.log"

WORKBENCH_HOST="${WORKBENCH_HOST:-127.0.0.1}"
WORKBENCH_PORT="${WORKBENCH_PORT:-8765}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
OPEN_BROWSER="${OPEN_BROWSER:-1}"

if [[ "$WORKBENCH_HOST" == "0.0.0.0" || "$WORKBENCH_HOST" == "::" ]]; then
  BROWSER_HOST="127.0.0.1"
else
  BROWSER_HOST="$WORKBENCH_HOST"
fi
WORKBENCH_URL="http://$BROWSER_HOST:$WORKBENCH_PORT"

mkdir -p "$RUN_DIR"

command_for_pid() {
  ps -p "$1" -o command= 2>/dev/null || true
}

process_is_live() {
  local pid="${1:-}"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  local state
  state="$(ps -p "$pid" -o stat= 2>/dev/null | tr -d '[:space:]')"
  [[ -n "$state" && "$state" != Z* ]]
}

is_workbench_pid() {
  local pid="${1:-}"
  process_is_live "$pid" || return 1
  local command
  command="$(command_for_pid "$pid")"
  [[ -n "$command" ]] || return 1
  [[ "$command" == *"study_workbench/server.py"* || "$command" == *"$SERVER_SCRIPT"* ]]
}

pid_from_file() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid
  pid="$(tr -d '[:space:]' < "$PID_FILE")"
  if is_workbench_pid "$pid"; then
    print -r -- "$pid"
    return 0
  fi
  rm -f "$PID_FILE"
  return 1
}

pid_from_port() {
  command -v lsof >/dev/null 2>&1 || return 1
  local pid
  pid="$(lsof -tiTCP:"$WORKBENCH_PORT" -sTCP:LISTEN 2>/dev/null | head -n 1)"
  if is_workbench_pid "$pid"; then
    print -r -- "$pid"
    return 0
  fi
  return 1
}

port_owner_pid() {
  command -v lsof >/dev/null 2>&1 || return 1
  lsof -tiTCP:"$WORKBENCH_PORT" -sTCP:LISTEN 2>/dev/null | head -n 1
}

find_workbench_pid() {
  local pid
  if pid="$(pid_from_file)"; then
    print -r -- "$pid"
    return 0
  fi
  if pid="$(pid_from_port)"; then
    print -r -- "$pid" > "$PID_FILE"
    print -r -- "$pid"
    return 0
  fi
  return 1
}

health_ok() {
  curl --max-time 1.5 --silent --fail "$WORKBENCH_URL/api/health" 2>/dev/null |
    grep -q '"ok"[[:space:]]*:[[:space:]]*true'
}

code_fingerprint_local() {
  {
    find "$SCRIPT_DIR/study_workbench" -maxdepth 1 -type f -name '*.py' -print 2>/dev/null
    find "$SCRIPT_DIR/study_workbench/skill/english-periodical-study/scripts" -maxdepth 1 -type f -name '*.py' -print 2>/dev/null
    find "$SCRIPT_DIR/study_workbench/skill/english-periodical-study/assets" -maxdepth 1 -type f -print 2>/dev/null
  } |
    LC_ALL=C sort |
    xargs cat 2>/dev/null |
    shasum -a 256 2>/dev/null |
    awk '{print $1}'
}

code_fingerprint_running() {
  curl --max-time 1.5 --silent "$WORKBENCH_URL/api/config" 2>/dev/null |
    "$PYTHON_BIN" -c 'import json,sys; print((json.load(sys.stdin) or {}).get("code_fingerprint",""))' 2>/dev/null
}

open_workbench() {
  [[ "$OPEN_BROWSER" == "1" ]] || return 0
  if command -v open >/dev/null 2>&1; then
    open "$WORKBENCH_URL" >/dev/null 2>&1 || true
  fi
}

start_workbench() {
  local pid running_hash local_hash
  if pid="$(find_workbench_pid)"; then
    if health_ok; then
      running_hash="$(code_fingerprint_running)"
      local_hash="$(code_fingerprint_local)"
      if [[ -n "$local_hash" && "$running_hash" != "$local_hash" ]]; then
        print "检测到本地服务代码已更新，正在自动重启 Margin 深读工作台…"
        stop_workbench
        start_workbench
        return $?
      fi
      print "Margin 深读工作台已经在运行。"
      print "PID: $pid"
      print "地址: $WORKBENCH_URL"
      open_workbench
      return 0
    fi
    print -u2 "发现 Margin 深读工作台进程（PID: $pid），但服务没有响应。"
    print -u2 "请执行: $0 restart"
    return 1
  fi

  local owner
  owner="$(port_owner_pid)"
  if [[ -n "$owner" ]]; then
    print -u2 "端口 $WORKBENCH_PORT 已被其他进程占用（PID: $owner）。"
    print -u2 "请设置 WORKBENCH_PORT 后重新启动。"
    return 1
  fi

  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    print -u2 "找不到 Python: $PYTHON_BIN"
    return 1
  fi

  : > "$LOG_FILE"
  pid="$(
    "$PYTHON_BIN" "$LAUNCHER_SCRIPT" \
      "$PYTHON_BIN" \
      "$SERVER_SCRIPT" \
      "$WORKBENCH_HOST" \
      "$WORKBENCH_PORT" \
      "$LOG_FILE"
  )"
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    print -u2 "无法启动 Margin 深读工作台。"
    tail -n 20 "$LOG_FILE" >&2
    return 1
  fi
  print -r -- "$pid" > "$PID_FILE"

  local attempt
  for attempt in {1..40}; do
    if ! process_is_live "$pid"; then
      break
    fi
    if health_ok; then
      print "Margin 深读工作台已启动。"
      print "PID: $pid"
      print "地址: $WORKBENCH_URL"
      print "日志: $LOG_FILE"
      open_workbench
      return 0
    fi
    sleep 0.25
  done

  print -u2 "Margin 深读工作台启动失败。最近日志："
  tail -n 20 "$LOG_FILE" >&2
  if process_is_live "$pid"; then
    kill -TERM "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
  return 1
}

stop_workbench() {
  local pid
  if ! pid="$(find_workbench_pid)"; then
    rm -f "$PID_FILE"
    print "Margin 深读工作台当前未运行。"
    return 0
  fi

  print "正在关闭 Margin 深读工作台（PID: $pid）…"
  kill -TERM "$pid" 2>/dev/null || true

  local attempt
  for attempt in {1..40}; do
    if ! process_is_live "$pid"; then
      rm -f "$PID_FILE"
      print "Margin 深读工作台已关闭。"
      return 0
    fi
    sleep 0.25
  done

  print -u2 "服务没有在预期时间内退出，正在结束进程 $pid。"
  kill -KILL "$pid" 2>/dev/null || true
  rm -f "$PID_FILE"
  sleep 0.2
  if process_is_live "$pid"; then
    print -u2 "无法结束进程 $pid。"
    return 1
  fi
  print "Margin 深读工作台已关闭。"
}

show_status() {
  local pid
  if pid="$(find_workbench_pid)"; then
    if health_ok; then
      print "状态: 运行中"
      print "PID: $pid"
      print "地址: $WORKBENCH_URL"
      print "日志: $LOG_FILE"
      return 0
    fi
    print "状态: 进程存在，但服务无响应"
    print "PID: $pid"
    print "地址: $WORKBENCH_URL"
    print "日志: $LOG_FILE"
    return 1
  fi
  print "状态: 已停止"
  return 1
}

run_action() {
  case "$1" in
    start)
      start_workbench
      ;;
    stop)
      stop_workbench
      ;;
    restart)
      stop_workbench && start_workbench
      ;;
    status)
      show_status
      ;;
    *)
      print -u2 "用法: $0 [start|stop|restart|status]"
      return 2
      ;;
  esac
}

if (( $# > 0 )); then
  run_action "$1"
  exit $?
fi

print "MARGIN · 深读工作台"
print "----------------------"
print "1  启动"
print "2  关闭"
print "3  重启"
print "4  查看状态"
print
read -r "choice?请选择 [1]: "
choice="${choice:-1}"

case "$choice" in
  1) action="start" ;;
  2) action="stop" ;;
  3) action="restart" ;;
  4) action="status" ;;
  *)
    print -u2 "无效选项。"
    exit 2
    ;;
esac

run_action "$action"
result=$?
print
read -r "?按回车键关闭窗口…"
exit $result
