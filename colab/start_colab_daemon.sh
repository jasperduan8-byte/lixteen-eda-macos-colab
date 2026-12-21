#!/usr/bin/env bash
# Background daemon launcher for Google Colab (Ubuntu Linux).
# Starts uvicorn (FastAPI compute gateway) + Cloudflare Quick Tunnel in background
# and outputs a pairing JSON payload for the macOS Lixteen EDA client.

set -euo pipefail

PORT="${LIXTEEN_COLAB_PORT:-8765}"
DATA_ROOT="${LIXTEEN_DATA_ROOT:-/content/drive/MyDrive/LixteenEDA_Colab}"
BUILD_DIR="${LIXTEEN_BUILD_DIR:-/content/build-linux}"
SERVER_PY="${LIXTEEN_SERVER_PY:-/content/lixteen-macos-colab/colab/server.py}"
LOG_DIR="${DATA_ROOT}/logs"
mkdir -p "${DATA_ROOT}" "${LOG_DIR}"

if [[ -z "${LIXTEEN_COLAB_TOKEN:-}" ]]; then
    LIXTEEN_COLAB_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    export LIXTEEN_COLAB_TOKEN
fi

export LIXTEEN_BUILD_DIR="${BUILD_DIR}"
export LIXTEEN_DATA_ROOT="${DATA_ROOT}"
export LIXTEEN_COLAB_PORT="${PORT}"
export LIXTEEN_COLAB_HOST="127.0.0.1"
export LIXTEEN_BRIDGE_CLIENT_PY="${LIXTEEN_BRIDGE_CLIENT_PY:-${DATA_ROOT}/bridge_client.py}"

# Stop any previous instance cleanly
pkill -f "uvicorn.*server:app" 2>/dev/null || true
pkill -f "python3.*server.py" 2>/dev/null || true
pkill -f "cloudflared tunnel --url" 2>/dev/null || true
sleep 1

echo "[1/3] Starting Lixteen Colab Compute Gateway on 127.0.0.1:${PORT} ..."
nohup python3 "${SERVER_PY}" > "${LOG_DIR}/gateway.log" 2>&1 < /dev/null &
GW_PID=$!
echo "${GW_PID}" > "${DATA_ROOT}/gateway.pid"

for _ in $(seq 1 30); do
    if curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done

echo "[2/3] Starting Cloudflare Quick Tunnel ..."
if ! command -v cloudflared >/dev/null 2>&1; then
    echo "[ERR] cloudflared not installed. Install it first in the Colab setup cell." >&2
    exit 1
fi

nohup cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:${PORT}" > "${LOG_DIR}/tunnel.log" 2>&1 < /dev/null &
TUN_PID=$!
echo "${TUN_PID}" > "${DATA_ROOT}/tunnel.pid"

PUBLIC_URL=""
for _ in $(seq 1 40); do
    PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "${LOG_DIR}/tunnel.log" | head -n 1 || true)"
    if [[ -n "${PUBLIC_URL}" ]]; then
        break
    fi
    sleep 0.5
done

if [[ -z "${PUBLIC_URL}" ]]; then
    echo "[ERR] Failed to obtain trycloudflare.com URL. Check ${LOG_DIR}/tunnel.log" >&2
    exit 1
fi

PAIR_FILE="${DATA_ROOT}/pair_config.json"
python3 - "${PUBLIC_URL}" "${LIXTEEN_COLAB_TOKEN}" "${PAIR_FILE}" <<'PY'
import json, sys, time
url, token, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
cfg = {
    "endpoint": url,
    "token": token,
    "web_console": f"{url}/#token={token}",
    "macos_one_liner": f'curl -fsSL "{url}/download/bridge_client.py" -o ~/lixteen_bridge.py && python3 ~/lixteen_bridge.py pair --url "{url}" --token "{token}"',
    "created_at": int(time.time()),
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
print("=================================================================")
print("[3/3] Lixteen EDA Colab 后台已就绪！请在 macOS 上选择任一方式使用：")
print("-----------------------------------------------------------------")
print("1) macOS 浏览器直接打开控制台（零安装）：")
print(f"   {cfg['web_console']}")
print("")
print("2) macOS 终端一键下载并配对本地桥接 CLI（支持 KiCad 工程同步 + MCP 代理）：")
print(f"   {cfg['macos_one_liner']}")
print("=================================================================")
PY
chmod 600 "${PAIR_FILE}"
echo "[OK] Daemon running in background (GW_PID=${GW_PID}, TUN_PID=${TUN_PID})."
