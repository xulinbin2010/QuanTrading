#!/bin/bash
# 启动或平滑重启 QuanTrading Web UI（若服务已在运行会自动先停再启）
# 用法：./start_web.sh [--dev]

set -u
cd "$(dirname "$0")"

UV_BIN="${UV_BIN:-uv}"
if ! command -v "${UV_BIN}" >/dev/null 2>&1; then
    echo "未找到 uv，请先安装 uv 或设置 UV_BIN"
    exit 1
fi

PNPM_BIN="${PNPM_BIN:-pnpm}"
WEB_HOST="${WEB_HOST:-0.0.0.0}"
DEV_MODE=0
if [ "${1:-}" = "--dev" ]; then
    DEV_MODE=1
    if ! command -v "${PNPM_BIN}" >/dev/null 2>&1; then
        echo "未找到 pnpm，请先安装 pnpm 或设置 PNPM_BIN"
        exit 1
    fi
fi

detect_lan_ip() {
    local ip=""
    for iface in en0 en1; do
        ip=$(ipconfig getifaddr "${iface}" 2>/dev/null || true)
        if [ -n "${ip}" ]; then
            echo "${ip}"
            return
        fi
    done
    ifconfig 2>/dev/null | awk '/inet / && $2 != "127.0.0.1" { print $2; exit }'
}

is_running() {
    kill -0 "$1" 2>/dev/null
}

port_pids() {
    lsof -ti:"$1" 2>/dev/null || true
}

# 自我脱离终端：首次调用时若已有实例在运行则先平滑停止，再用 nohup 后台启动自身。
if [ -z "${__WEB_DAEMONIZED:-}" ]; then
    NEED_STOP=0
    if [ -f .web.pid ]; then
        OLD_PID=$(cat .web.pid)
        if [ -n "${OLD_PID}" ] && is_running "${OLD_PID}"; then
            NEED_STOP=1
        else
            rm -f .web.pid
        fi
    fi

    if [ -n "$(port_pids 3001)" ]; then
        NEED_STOP=1
    fi
    if [ "${DEV_MODE}" -eq 1 ] && [ -n "$(port_pids 5178)" ]; then
        NEED_STOP=1
    fi

    if [ "${NEED_STOP}" -eq 1 ]; then
        echo "检测到 Web 服务已在运行，正在自动重启..."
        ./stop_web.sh
        # 停止后再确认端口已完全释放
        for PORT in 3001 $([ "${DEV_MODE}" -eq 1 ] && echo 5178); do
            REMAINING=$(port_pids "${PORT}")
            if [ -n "${REMAINING}" ]; then
                echo "端口 ${PORT} 仍被占用 (PID: ${REMAINING})，无法完成重启，请手动检查"
                exit 1
            fi
        done
    fi

    export __WEB_DAEMONIZED=1
    nohup "$0" "$@" > web_session.log 2>&1 < /dev/null &
    DAEMON_PID=$!
    disown

    READY=0
    for _ in $(seq 1 20); do
        if curl -sf http://127.0.0.1:3001/api/health >/dev/null 2>&1; then
            READY=1
            break
        fi
        if ! is_running "${DAEMON_PID}"; then
            break
        fi
        sleep 1
    done

    if [ "${READY}" -eq 1 ]; then
        LAN_IP=$(detect_lan_ip)
        echo "服务已后台启动 (wrapper PID: ${DAEMON_PID})，日志：web_session.log"
        if [ "${DEV_MODE}" -eq 1 ]; then
            echo "  前端 UI:  http://localhost:5178  (代理 /api → 3001)"
            if [ "${WEB_HOST}" = "0.0.0.0" ] && [ -n "${LAN_IP}" ]; then
                echo "  局域网:   http://${LAN_IP}:5178"
            fi
            echo "  后端 API: http://127.0.0.1:3001 (监听 ${WEB_HOST}:3001)"
        else
            echo "  本机地址：http://127.0.0.1:3001"
            if [ "${WEB_HOST}" = "0.0.0.0" ] && [ -n "${LAN_IP}" ]; then
                echo "  局域网：  http://${LAN_IP}:3001"
            fi
        fi
        echo "停止：./stop_web.sh（重启直接再次执行 ./start_web.sh；仅本机可加 WEB_HOST=127.0.0.1）"
        exit 0
    fi

    echo "服务启动失败，健康检查未通过；请查看 web_session.log（开发模式另看 server.log）"
    exit 1
fi

RUNNER=("${UV_BIN}" run --locked --no-dev python)

if [ "${1:-}" = "--dev" ]; then
  # 开发模式：FastAPI 热重载 + Vite dev server（两个进程）
  echo "开发模式启动..."
  echo "  前端 UI:  http://localhost:5178  (代理 /api → 3001)"
  echo ""
  "${RUNNER[@]}" -m web.server --host "${WEB_HOST}" --reload > server.log 2>&1 &
  BACKEND_PID=$!
  echo "${BACKEND_PID}" > .web.pid
  echo "  后端 API: http://${WEB_HOST}:3001 (PID: ${BACKEND_PID})"

  echo -n "  等待后端就绪..."
  BACKEND_READY=0
  for _ in $(seq 1 20); do
    sleep 1
    if curl -sf http://127.0.0.1:3001/api/health >/dev/null 2>&1; then
      BACKEND_READY=1
      echo " 就绪 ✓"
      break
    fi
    echo -n "."
  done
  echo ""

  if [ "${BACKEND_READY}" -ne 1 ]; then
    echo "后端未就绪，停止本次启动；请查看 server.log"
    kill "${BACKEND_PID}" 2>/dev/null || true
    rm -f .web.pid
    exit 1
  fi

  cd web/frontend && "${PNPM_BIN}" run dev -- --host "${WEB_HOST}"
else
  echo "生产模式启动..."
  "${RUNNER[@]}" -m web.server --host "${WEB_HOST}" &
  BACKEND_PID=$!
  echo "${BACKEND_PID}" > .web.pid
  echo "  地址：http://${WEB_HOST}:3001 (PID: ${BACKEND_PID})"
  wait "${BACKEND_PID}"
fi
