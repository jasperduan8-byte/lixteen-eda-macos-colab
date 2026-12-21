#!/usr/bin/env bash
# One-command native macOS (Apple Silicon arm64 / Intel x86_64) build & verification script.
# Builds Lixteen EDA C++20 Core, lixteen-mcp-server, and lixteen-compute-cli natively on macOS,
# then verifies POSIX UDS IPC, libcurl, libngspice.dylib, and real SI/PI/Thermal/RF-FDTD/Autorouter.

set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "[ERR] Please run this script on macOS (Darwin)." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PATCH_FILE="${KIT_ROOT}/patches/0001-posix-macos-colab-core.patch"
WORK_DIR="${LIXTEEN_MACOS_WORKDIR:-$HOME/LixteenEDA_macOS_Build}"
REPO_DIR="${WORK_DIR}/Lixteen_Eda_Public"
BUILD_DIR="${WORK_DIR}/build-macos-$(uname -m)"

mkdir -p "${WORK_DIR}"

echo "=== [1/5] Checking Xcode CLT & Homebrew Dependencies ==="
if ! xcode-select -p >/dev/null 2>&1; then
    echo "[ERR] Xcode Command Line Tools not found. Run: xcode-select --install" >&2
    exit 1
fi
if ! command -v brew >/dev/null 2>&1; then
    echo "[ERR] Homebrew not found. Install from https://brew.sh" >&2
    exit 1
fi

BREW_PREFIX="$(brew --prefix)"
brew list cmake ninja sqlite zlib curl libngspice >/dev/null 2>&1 || \
    brew install cmake ninja sqlite zlib curl libngspice

echo "=== [2/5] Preparing Lixteen_Eda_Public Source + POSIX/macOS Patch ==="
if [[ ! -d "${REPO_DIR}/.git" ]]; then
    git clone --depth 1 https://github.com/lsl116-lsl/Lixteen_Eda_Public.git "${REPO_DIR}"
fi
if [[ ! -f "${REPO_DIR}/src/lixteen/compute_cli_main.cpp" ]]; then
    git -C "${REPO_DIR}" apply "${PATCH_FILE}"
fi

echo "=== [3/5] Configuring & Compiling Native macOS $(uname -m) C++20 Binaries ==="
cmake -G Ninja \
    -S "${REPO_DIR}/src/lixteen" \
    -B "${BUILD_DIR}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_OSX_ARCHITECTURES="$(uname -m)" \
    -DCMAKE_OSX_DEPLOYMENT_TARGET="13.0" \
    -DCMAKE_PREFIX_PATH="${BREW_PREFIX};${BREW_PREFIX}/opt/sqlite;${BREW_PREFIX}/opt/curl"

cmake --build "${BUILD_DIR}" -j"$(sysctl -n hw.ncpu)"

echo "=== [4/5] Running Native macOS Verification Suite ==="
"${BUILD_DIR}/lixteen-mcp-server" --self-test
"${BUILD_DIR}/lixteen-compute-cli" selftest_posix
"${BUILD_DIR}/lixteen-compute-cli" ngspice
echo '{"is_differential":true,"target_ohms":90.0}' | "${BUILD_DIR}/lixteen-compute-cli" impedance
echo '{"board_w_mm":60,"board_h_mm":40,"power_w":2.0}' | "${BUILD_DIR}/lixteen-compute-cli" thermal
"${BUILD_DIR}/lixteen-compute-cli" autoroute | head -n 30

echo "=== [5/5] Done! Native macOS Binaries Ready ==="
echo "  MCP Server : ${BUILD_DIR}/lixteen-mcp-server"
echo "  Compute CLI: ${BUILD_DIR}/lixteen-compute-cli"
echo "  Colab CLI  : ${KIT_ROOT}/macos/bridge_client.py"
