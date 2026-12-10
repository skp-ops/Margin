#!/usr/bin/env bash

# Start, stop, restart, or inspect the local Margin study workbench.
# Supported shells:
#   macOS: Terminal / iTerm / any Bash-compatible terminal
#   Windows: Git Bash / MSYS2 / Cygwin
#
# CLI:
#   bash ./launch.sh start
#   bash ./launch.sh stop
#   bash ./launch.sh restart
#   bash ./launch.sh status
#
# Optional environment variables:
#   WORKBENCH_HOST=127.0.0.1
#   WORKBENCH_PORT=8765
#   PYTHON_BIN=python3
#   OPEN_BROWSER=0

set -u
set -o pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SERVER_SCRIPT="$SCRIPT_DIR/study_workbench/server.py"
LAUNCHER_SCRIPT="$SCRIPT_DIR/study_workbench/launch_server.py"
RUN_DIR="$SCRIPT_DIR/data/run"
PID_FILE="$RUN_DIR/workbench.pid"
LOG_FILE="$RUN_DIR/workbench.log"

WORKBENCH_HOST="${WORKBENCH_HOST:-127.0.0.1}"
WORKBENCH_PORT="${WORKBENCH_PORT:-8765}"
PYTHON_BIN="${PYTHON_BIN:-}"
OPEN_BROWSER="${OPEN_BROWSER:-1}"

case "$WORKBENCH_HOST" in
  0.0.0.0|::)
    BROWSER_HOST="127.0.0.1"
    ;;
  *:*)
    BROWSER_HOST="[$WORKBENCH_HOST]"
    ;;
  *)
    BROWSER_HOST="$WORKBENCH_HOST"
    ;;
esac
WORKBENCH_URL="http://$BROWSER_HOST:$WORKBENCH_PORT"

PLATFORM="unix"
case "$(uname -s 2>/dev/null || true)" in
  Darwin*)
    PLATFORM="macos"
    ;;
  MINGW*|MSYS*|CYGWIN*)
    PLATFORM="windows"
    ;;
esac

mkdir -p "$RUN_DIR"

resolve_python() {
  local candidate

  if [[ -n "$PYTHON_BIN" ]]; then
    if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
      printf '找不到 Python: %s\n' "$PYTHON_BIN" >&2
      return 1
    fi
    if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      printf 'Margin 需要 Python 3.11 或更高版本: %s\n' "$PYTHON_BIN" >&2
      return 1
    fi
    return 0
  fi

  for candidate in python3 python py; do
    if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      return 0
    fi
  done

  printf '找不到 Python 3.11 或更高版本。请安装 Python，或设置 PYTHON_BIN。\n' >&2
  return 1
}

windows_process_image_name() {
  local pid="${1:-}" output lower
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  output="$(
    MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
      tasklist.exe /NH /FO CSV 2>/dev/null |
      awk -F'","' -v target="$pid" '$2 == target { print; exit }'
  )" || return 1
  lower="$(printf '%s' "$output" | tr '[:upper:]' '[:lower:]')"
  [[ "$lower" =~ ^\"python[^\"]*\.exe\" || "$lower" =~ ^\"py\.exe\" ]]
}

windows_process_command() {
  local pid="${1:-}" result=""
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1

  if command -v powershell.exe >/dev/null 2>&1; then
    result="$(
      MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
        powershell.exe -NoProfile -NonInteractive -Command \
        "[Console]::Out.Write((Get-CimInstance Win32_Process -Filter 'ProcessId=$pid').CommandLine)" \
        2>/dev/null
    )" || true
  fi

  if [[ -z "$result" ]] && command -v wmic.exe >/dev/null 2>&1; then
    result="$(
      MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
        wmic.exe process where "ProcessId=$pid" get CommandLine /value 2>/dev/null |
        tr -d '\r' |
        sed -n 's/^CommandLine=//p'
    )" || true
  fi

  printf '%s' "$result"
  [[ -n "$result" ]]
}

process_command_for_pid() {
  local pid="${1:-}"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1

  if [[ "$PLATFORM" == "windows" ]]; then
    windows_process_command "$pid"
  else
    ps -p "$pid" -o command= 2>/dev/null || true
  fi
}

process_is_live() {
  local pid="${1:-}"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1

  if [[ "$PLATFORM" == "windows" ]]; then
    windows_process_image_name "$pid"
  else
    kill -0 "$pid" >/dev/null 2>&1
  fi
}

health_ok() {
  local payload

  if command -v curl >/dev/null 2>&1; then
    payload="$(
      curl --connect-timeout 1 --max-time 2 --silent --fail \
        "$WORKBENCH_URL/api/health" 2>/dev/null
    )" || return 1
    [[ "$payload" == *'"ok":true'* || "$payload" == *'"ok": true'* ]]
    return
  fi

  resolve_python >/dev/null 2>&1 || return 1
  "$PYTHON_BIN" - "$WORKBENCH_URL/api/health" <<'PY' >/dev/null 2>&1
import json
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=2) as response:
    payload = json.loads(response.read().decode("utf-8"))
raise SystemExit(0 if payload.get("ok") is True else 1)
PY
}

is_workbench_pid() {
  local pid="${1:-}" command=""
  process_is_live "$pid" || return 1
  command="$(process_command_for_pid "$pid" 2>/dev/null || true)"
  if [[ -n "$command" ]]; then
    [[ "$command" == *"study_workbench"*"server.py"* ||
      "$command" == *"$SERVER_SCRIPT"* ]]
    return
  fi
  health_ok
}

port_owner_pid() {
  local pid=""

  if [[ "$PLATFORM" == "windows" ]]; then
    pid="$(
      MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
        netstat.exe -ano -p tcp 2>/dev/null |
        awk -v port="$WORKBENCH_PORT" '
          $2 ~ (":" port "$") && toupper($(NF - 1)) ~ /LISTEN/ && $NF ~ /^[0-9]+$/ {
            print $NF
            exit
          }
        '
    )" || true
  elif command -v lsof >/dev/null 2>&1; then
    pid="$(lsof -tiTCP:"$WORKBENCH_PORT" -sTCP:LISTEN 2>/dev/null | head -n 1)"
  elif command -v ss >/dev/null 2>&1; then
    pid="$(
      ss -ltnp "sport = :$WORKBENCH_PORT" 2>/dev/null |
        sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' |
        head -n 1
    )"
  fi

  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "$pid"
}

pid_from_file() {
  local pid
  [[ -f "$PID_FILE" ]] || return 1
  pid="$(tr -d '[:space:]' < "$PID_FILE")"
  if is_workbench_pid "$pid"; then
    printf '%s\n' "$pid"
    return 0
  fi
  rm -f "$PID_FILE"
  return 1
}

pid_from_port() {
  local pid
  pid="$(port_owner_pid 2>/dev/null || true)"
  if is_workbench_pid "$pid"; then
    printf '%s\n' "$pid" > "$PID_FILE"
    printf '%s\n' "$pid"
    return 0
  fi
  return 1
}

find_workbench_pid() {
  local pid
  if pid="$(pid_from_file)"; then
    printf '%s\n' "$pid"
    return 0
  fi
  if pid="$(pid_from_port)"; then
    printf '%s\n' "$pid"
    return 0
  fi
  return 1
}

code_fingerprint_local() {
  "$PYTHON_BIN" - "$SCRIPT_DIR" <<'PY'
import hashlib
import sys
from pathlib import Path

root = Path(sys.argv[1])
app = root / "study_workbench"
runtime_paths = list(app.glob("*.py"))
runtime_paths.extend((app / "skill" / "english-periodical-study" / "scripts").glob("*.py"))
runtime_paths.extend((app / "skill" / "english-periodical-study" / "assets").glob("*"))
digest = hashlib.sha256()
for path in sorted(runtime_paths):
    try:
        digest.update(path.read_bytes())
    except OSError:
        continue
print(digest.hexdigest())
PY
}

code_fingerprint_running() {
  "$PYTHON_BIN" - "$WORKBENCH_URL/api/config" <<'PY'
import json
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=2) as response:
    payload = json.loads(response.read().decode("utf-8"))
print(payload.get("code_fingerprint", "") if isinstance(payload, dict) else "")
PY
}

open_workbench() {
  [[ "$OPEN_BROWSER" == "1" ]] || return 0

  case "$PLATFORM" in
    macos)
      if command -v open >/dev/null 2>&1; then
        open "$WORKBENCH_URL" >/dev/null 2>&1 || true
      fi
      ;;
    windows)
      if command -v rundll32.exe >/dev/null 2>&1; then
        MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
          rundll32.exe url.dll,FileProtocolHandler "$WORKBENCH_URL" >/dev/null 2>&1 || true
      elif command -v cmd.exe >/dev/null 2>&1; then
        MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
          cmd.exe /d /c start "" "$WORKBENCH_URL" >/dev/null 2>&1 || true
      fi
      ;;
    *)
      if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$WORKBENCH_URL" >/dev/null 2>&1 || true
      fi
      ;;
  esac
}

print_log_tail() {
  if [[ -s "$LOG_FILE" ]]; then
    tail -n 20 "$LOG_FILE" >&2
  fi
}

terminate_pid() {
  local pid="${1:-}"
  if [[ "$PLATFORM" == "windows" ]]; then
    MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
      taskkill.exe /PID "$pid" /T >/dev/null 2>&1 && return 0
    # Detached console Python processes reject a regular taskkill.
    MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
      taskkill.exe /PID "$pid" /T /F >/dev/null 2>&1 || true
  else
    kill -TERM "$pid" >/dev/null 2>&1 || true
  fi
}

force_terminate_pid() {
  local pid="${1:-}"
  if [[ "$PLATFORM" == "windows" ]]; then
    MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 \
      taskkill.exe /PID "$pid" /T /F >/dev/null 2>&1 || true
  else
    kill -KILL "$pid" >/dev/null 2>&1 || true
  fi
}

start_workbench() {
  local pid running_hash local_hash owner attempt

  resolve_python || return 1

  if pid="$(find_workbench_pid)"; then
    if health_ok; then
      running_hash="$(code_fingerprint_running 2>/dev/null || true)"
      local_hash="$(code_fingerprint_local 2>/dev/null || true)"
      if [[ -n "$local_hash" && "$running_hash" != "$local_hash" ]]; then
        printf '检测到本地服务代码已更新，正在自动重启 Margin 深读工作台...\n'
        stop_workbench || return 1
        start_workbench
        return $?
      fi
      printf 'Margin 深读工作台已经在运行。\n'
      printf 'PID: %s\n' "$pid"
      printf '地址: %s\n' "$WORKBENCH_URL"
      open_workbench
      return 0
    fi
    printf '发现 Margin 深读工作台进程（PID: %s），但服务没有响应。\n' "$pid" >&2
    printf '请执行: %s restart\n' "$0" >&2
    return 1
  fi

  owner="$(port_owner_pid 2>/dev/null || true)"
  if [[ -n "$owner" ]]; then
    printf '端口 %s 已被其他进程占用（PID: %s）。\n' "$WORKBENCH_PORT" "$owner" >&2
    printf '请设置 WORKBENCH_PORT 后重新启动。\n' >&2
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
  pid="$(printf '%s' "$pid" | tr -d '[:space:]')"
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    printf '无法启动 Margin 深读工作台。\n' >&2
    print_log_tail
    return 1
  fi
  printf '%s\n' "$pid" > "$PID_FILE"

  attempt=0
  while [[ "$attempt" -lt 40 ]]; do
    if ! process_is_live "$pid"; then
      break
    fi
    if health_ok; then
      printf 'Margin 深读工作台已启动。\n'
      printf 'PID: %s\n' "$pid"
      printf '地址: %s\n' "$WORKBENCH_URL"
      printf '日志: %s\n' "$LOG_FILE"
      open_workbench
      return 0
    fi
    sleep 0.25
    attempt=$((attempt + 1))
  done

  printf 'Margin 深读工作台启动失败。最近日志：\n' >&2
  print_log_tail
  if process_is_live "$pid"; then
    terminate_pid "$pid"
  fi
  rm -f "$PID_FILE"
  return 1
}

stop_workbench() {
  local pid attempt

  if ! pid="$(find_workbench_pid)"; then
    rm -f "$PID_FILE"
    printf 'Margin 深读工作台当前未运行。\n'
    return 0
  fi

  printf '正在关闭 Margin 深读工作台（PID: %s）...\n' "$pid"
  terminate_pid "$pid"

  attempt=0
  while [[ "$attempt" -lt 40 ]]; do
    if ! process_is_live "$pid"; then
      rm -f "$PID_FILE"
      printf 'Margin 深读工作台已关闭。\n'
      return 0
    fi
    sleep 0.25
    attempt=$((attempt + 1))
  done

  printf '服务没有在预期时间内退出，正在结束进程 %s。\n' "$pid" >&2
  force_terminate_pid "$pid"
  rm -f "$PID_FILE"
  sleep 0.2
  if process_is_live "$pid"; then
    printf '无法结束进程 %s。\n' "$pid" >&2
    return 1
  fi
  printf 'Margin 深读工作台已关闭。\n'
}

show_status() {
  local pid
  if pid="$(find_workbench_pid)"; then
    if health_ok; then
      printf '状态: 运行中\n'
      printf 'PID: %s\n' "$pid"
      printf '地址: %s\n' "$WORKBENCH_URL"
      printf '日志: %s\n' "$LOG_FILE"
      return 0
    fi
    printf '状态: 进程存在，但服务无响应\n'
    printf 'PID: %s\n' "$pid"
    printf '地址: %s\n' "$WORKBENCH_URL"
    printf '日志: %s\n' "$LOG_FILE"
    return 1
  fi
  printf '状态: 已停止\n'
  return 1
}

run_action() {
  case "${1:-}" in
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
      printf '用法: %s [start|stop|restart|status]\n' "$0" >&2
      return 2
      ;;
  esac
}

if [[ "$#" -gt 0 ]]; then
  run_action "$1"
  exit $?
fi

printf 'MARGIN · 深读工作台\n'
printf '%s\n' '----------------------'
printf '1  启动\n'
printf '2  关闭\n'
printf '3  重启\n'
printf '4  查看状态\n\n'
printf '请选择 [1]: '
IFS= read -r choice || choice=""
choice="${choice:-1}"

case "$choice" in
  1) action="start" ;;
  2) action="stop" ;;
  3) action="restart" ;;
  4) action="status" ;;
  *)
    printf '无效选项。\n' >&2
    exit 2
    ;;
esac

run_action "$action"
result=$?
printf '\n按回车键关闭窗口...'
IFS= read -r _ || true
exit "$result"
