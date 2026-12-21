#!/usr/bin/env bash
# Configures and builds Lixteen EDA on macOS (Standalone C++20 Core or Full .app Bundle).
# Usage:
#   ./build_macos.sh --repo /path/to/Lixteen_Eda_Public --mode standalone
#   ./build_macos.sh --repo /path/to/Lixteen_Eda_Public --mode full --sign -

set -euo pipefail

REPO_DIR=""
MODE="standalone"
BUILD_TYPE="Release"
CODESIGN_ID=""
ARCH="$(uname -m)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo) REPO_DIR="$2"; shift 2 ;;
        --mode) MODE="$2"; shift 2 ;;
        --type) BUILD_TYPE="$2"; shift 2 ;;
        --arch) ARCH="$2"; shift 2 ;;
        --sign) CODESIGN_ID="$2"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

if [[ -z "${REPO_DIR}" || ! -d "${REPO_DIR}/src/lixteen" ]]; then
    echo "[ERR] Provide --repo pointing to Lixteen_Eda_Public" >&2
    exit 1
fi

BREW_PREFIX="$(brew --prefix 2>/dev/null || echo /opt/homebrew)"
NCPU="$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"
VERSION="1.0.19"
if [[ -f "${REPO_DIR}/VERSION" ]]; then
    VERSION="$(tr -d '[:space:]' < "${REPO_DIR}/VERSION")"
fi

if [[ "${MODE}" == "standalone" ]]; then
    BUILD_DIR="${REPO_DIR}/.local/build/macos-${ARCH}-${BUILD_TYPE}-core"
    echo "=== Building Lixteen C++20 Core Standalone (macOS ${ARCH}, ${BUILD_TYPE}) ==="
    cmake -G Ninja \
        -S "${REPO_DIR}/src/lixteen" \
        -B "${BUILD_DIR}" \
        -DCMAKE_BUILD_TYPE="${BUILD_TYPE}" \
        -DCMAKE_OSX_ARCHITECTURES="${ARCH}" \
        -DCMAKE_OSX_DEPLOYMENT_TARGET="13.0" \
        -DCMAKE_IGNORE_PREFIX_PATH="${BREW_PREFIX};${BREW_PREFIX}/opt/sqlite;${BREW_PREFIX}/opt/curl;${BREW_PREFIX}/opt/zlib"
    cmake --build "${BUILD_DIR}" -j "${NCPU}"

    echo "=== Running POSIX Unix Domain Socket MCP Self-Test ==="
    "${BUILD_DIR}/lixteen-mcp-server" --self-test
    "${BUILD_DIR}/lixteen-compute-cli" info | head -n 25
    echo "[DONE] Standalone binaries built at ${BUILD_DIR}"
    exit 0
fi

BUILD_DIR="${REPO_DIR}/.local/build/macos-${ARCH}-${BUILD_TYPE}-full"
INSTALL_DIR="${REPO_DIR}/.local/install/macos-${ARCH}-${BUILD_TYPE}"

echo "=== Configuring Full KiCad 10.0.6 + Lixteen EDA (macOS ${ARCH}, v${VERSION}) ==="
cmake -G Ninja \
    -S "${REPO_DIR}/engine/kicad" \
    -B "${BUILD_DIR}" \
    -Wno-dev \
    -DCMAKE_BUILD_TYPE="${BUILD_TYPE}" \
    -DCMAKE_OSX_ARCHITECTURES="${ARCH}" \
    -DCMAKE_OSX_DEPLOYMENT_TARGET="13.0" \
    -DCMAKE_INSTALL_PREFIX="${INSTALL_DIR}" \
    -DCMAKE_PREFIX_PATH="${BREW_PREFIX};${BREW_PREFIX}/opt/icu4c;${BREW_PREFIX}/opt/gettext;${BREW_PREFIX}/opt/openssl@3" \
    -DKICAD_VERSION_EXTRA="Lixteen-${VERSION}-macOS" \
    -DKICAD_BUILD_QA_TESTS=OFF \
    -DKICAD_INSTALL_DEMOS=OFF \
    -DKICAD_SCRIPTING_WXPYTHON=OFF \
    -DKICAD_USE_SENTRY=OFF \
    -DKICAD_UPDATE_CHECK=OFF \
    -DKICAD_BUILD_I18N=ON

cmake --build "${BUILD_DIR}" -j "${NCPU}"
cmake --install "${BUILD_DIR}"

# Copy bundled Inter / SarasaUiSC / osifont fonts into .app/Contents/SharedSupport/fonts
APP_BUNDLE="${INSTALL_DIR}/KiCad.app"
if [[ -d "${APP_BUNDLE}" && -d "${REPO_DIR}/assets/fonts" ]]; then
    mkdir -p "${APP_BUNDLE}/Contents/SharedSupport/fonts"
    cp -f "${REPO_DIR}/assets/fonts/"* "${APP_BUNDLE}/Contents/SharedSupport/fonts/"
fi

if [[ -n "${CODESIGN_ID}" && -d "${APP_BUNDLE}" ]]; then
    echo "=== Signing ${APP_BUNDLE} with identity '${CODESIGN_ID}' ==="
    codesign --force --deep --sign "${CODESIGN_ID}" "${APP_BUNDLE}"
fi

echo "[DONE] Full macOS build ready at ${INSTALL_DIR}"
