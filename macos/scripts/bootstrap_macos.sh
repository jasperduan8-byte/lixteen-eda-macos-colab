#!/usr/bin/env bash
# Bootstraps the macOS (Apple Silicon arm64 / Intel x86_64) build toolchain for Lixteen EDA
# using Homebrew + Xcode Command Line Tools.

set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "[ERR] This script must be run on macOS (Darwin)." >&2
    exit 1
fi

echo "=== 1. Checking Xcode Command Line Tools ==="
if ! xcode-select -p >/dev/null 2>&1; then
    echo "Installing Xcode Command Line Tools..."
    xcode-select --install
    echo "Re-run this script after Xcode CLT installation completes."
    exit 1
fi
echo "[OK] clang++: $(which clang++) ($(clang++ --version | head -n 1))"

echo "=== 2. Checking Homebrew ==="
if ! command -v brew >/dev/null 2>&1; then
    echo "[ERR] Homebrew not found. Install from https://brew.sh first." >&2
    exit 1
fi
BREW_PREFIX="$(brew --prefix)"
echo "[OK] Homebrew prefix: ${BREW_PREFIX}"

echo "=== 3. Installing Lixteen Core + KiCad 10.0.6 Dependencies ==="
CORE_DEPS=(
    cmake
    ninja
    pkg-config
    sqlite
    zlib
    curl
    libngspice
    openssl@3
)

FULL_KICAD_DEPS=(
    swig
    gettext
    boost
    cairo
    harfbuzz
    glm
    opencascade
    icu4c
    libgit2
    nng
    protobuf
    zstd
    python@3.11
    glew
    unixodbc
    wxwidgets
)

MODE="${1:-core}"
if [[ "${MODE}" == "full" ]]; then
    brew install "${CORE_DEPS[@]}" "${FULL_KICAD_DEPS[@]}"
else
    brew install "${CORE_DEPS[@]}"
    echo "[TIP] Run '$0 full' when you are ready to build the full KiCad 10.0.6 + wxOSX GUI app."
fi

echo "=== 4. Verifying Key Tools ==="
cmake --version | head -n 1
ninja --version
echo "[DONE] macOS toolchain ready (${BREW_PREFIX})."
