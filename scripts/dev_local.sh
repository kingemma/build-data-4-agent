#!/usr/bin/env bash
# 一键启动本地开发服务（Admin API + Vue 前端 dev），Ctrl+C 自动停止并清理端口。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# 本地后端 OIDC 配置（infra/.env 已在 .gitignore 中忽略）
if [ -f infra/.env ]; then
  set -a
  # shellcheck disable=SC1091
  source infra/.env
  set +a
fi

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  if [ -x ".venv/Scripts/python.exe" ]; then
    PYTHON=".venv/Scripts/python.exe"
  elif [ -x ".venv/bin/python" ]; then
    PYTHON=".venv/bin/python"
  else
    PYTHON="python3"
  fi
fi

API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-5174}"
WEB_HOST="${WEB_HOST:-127.0.0.1}"
mkdir -p .runtime
API_LOG=".runtime/dev_api.log"
WEB_LOG=".runtime/dev_web.log"

port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -qE "[:.]${port}[[:space:]]"
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ano 2>/dev/null | grep -E "LISTENING|LISTEN" | grep -qE "[:.]${port}[[:space:]]"
  else
    return 1
  fi
}

for port in "$API_PORT" "$WEB_PORT"; do
  if port_in_use "$port"; then
    echo "端口 ${port} 已被占用，请先停止占用进程，或通过 API_PORT / WEB_PORT 指定其他端口" >&2
    exit 1
  fi
done

listener_pids() {
  local port="$1"
  if command -v taskkill >/dev/null 2>&1; then
    # Windows（Git Bash）：$! 是 MSYS PID，需要按端口找真实 Windows PID
    netstat -ano 2>/dev/null | grep -E "LISTENING|LISTEN" | grep -E "[:.]${port}[[:space:]]" | awk '{print $NF}' | sort -u
  fi
}

free_port() {
  local port="$1"
  local pid
  if command -v taskkill >/dev/null 2>&1; then
    for pid in $(listener_pids "$port"); do
      if [[ "$pid" =~ ^[0-9]+$ ]] && [ "$pid" != "0" ]; then
        taskkill //F //T //PID "$pid" >/dev/null 2>&1 || true
      fi
    done
  fi
}

PIDS=()
cleanup() {
  trap - EXIT INT TERM
  echo
  echo "正在停止本地开发服务并释放端口..."
  for pid in "${PIDS[@]:-}"; do
    if [ -n "${pid:-}" ]; then
      kill "$pid" >/dev/null 2>&1 || true
    fi
  done
  free_port "$API_PORT"
  free_port "$WEB_PORT"
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if ! port_in_use "$API_PORT" && ! port_in_use "$WEB_PORT"; then
      break
    fi
    sleep 0.2
  done
  echo "端口 ${API_PORT} / ${WEB_PORT} 已释放"
}
on_signal() {
  cleanup
  exit 0
}
trap cleanup EXIT
trap on_signal INT TERM

echo "启动 Admin API: http://127.0.0.1:${API_PORT}"
"$PYTHON" -m uvicorn core.admin_api.app:app --host 127.0.0.1 --port "$API_PORT" > "$API_LOG" 2>&1 &
PIDS+=("$!")

echo "启动前端 dev: http://${WEB_HOST}:${WEB_PORT}"
(
  cd web
  if [ -f node_modules/vite/bin/vite.js ]; then
    exec node node_modules/vite/bin/vite.js --host "$WEB_HOST" --port "$WEB_PORT" --strictPort
  fi
  exec pnpm dev --host "$WEB_HOST" --port "$WEB_PORT" --strictPort
) > "$WEB_LOG" 2>&1 &
PIDS+=("$!")

ready=0
for _ in $(seq 1 40); do
  if curl -fsS -m 2 "http://127.0.0.1:${API_PORT}/api/v1/health" >/dev/null 2>&1 \
    && curl -fsS -m 2 "http://${WEB_HOST}:${WEB_PORT}/" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done

if [ "$ready" -ne 1 ]; then
  echo "启动失败，最近日志如下：" >&2
  tail -n 30 "$API_LOG" >&2 || true
  tail -n 30 "$WEB_LOG" >&2 || true
  exit 1
fi

echo
echo "本地开发环境已就绪："
echo "  平台登录页: http://${WEB_HOST}:${WEB_PORT}/login"
echo "  Admin API : http://127.0.0.1:${API_PORT}/api/v1/health"
if curl -fsS -m 2 http://localhost:3000/.well-known/openid-configuration >/dev/null 2>&1; then
  echo "  OIDC IdP  : http://localhost:3000（LoginOne 已运行）"
else
  echo "  OIDC IdP  : 未检测到 http://localhost:3000，企业 OIDC 登录需先启动 LoginOne"
fi
echo "日志: ${API_LOG} / ${WEB_LOG}"
echo "按 Ctrl+C 停止服务并自动释放端口"

while true; do
  for pid in "${PIDS[@]}"; do
    if ! kill -0 "$pid" >/dev/null 2>&1; then
      echo "检测到子进程退出，正在停止其余服务..." >&2
      exit 1
    fi
  done
  sleep 1
done
