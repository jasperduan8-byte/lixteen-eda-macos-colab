# Lixteen EDA — macOS + Google Colab Hybrid Cloud Edition

Based on [`lsl116-lsl/Lixteen_Eda_Public`](https://github.com/lsl116-lsl/Lixteen_Eda_Public) (v1.0.19, KiCad 10.0.6 + C++20).

## Quick Start

### 1. Download Native macOS Apple Silicon (`arm64`) Build
Open the **Actions** tab → latest **Build Lixteen EDA macOS (arm64)** run → download `lixteen-eda-macos-arm64-standalone`, then unzip on your Mac:

```bash
tar -xzf lixteen-eda-macos-arm64.tar.gz
cd lixteen-eda-macos-arm64
./lixteen-mcp-server --self-test
./lixteen-compute-cli info
./lixteen-compute-cli autoroute
```

*(Install `brew install libngspice` on macOS to enable local SPICE / SI / PI simulation alongside the Colab cloud backend.)*

### 2. Run Heavy Compute Backend in Google Colab
Upload `colab/Lixteen_EDA_Colab_Backend.ipynb`, `colab/server.py`, `colab/start_colab_daemon.sh`, and `patches/0001-posix-macos-colab-core.patch` to `/MyDrive/LixteenEDA_Colab/`, run all cells in Colab, then pair from macOS:

```bash
python3 bridge_client.py pair --url <COLAB_TUNNEL_URL> --token <BEARER_TOKEN>
python3 bridge_client.py run ngspice
python3 bridge_client.py run si
python3 bridge_client.py run pi
python3 bridge_client.py run thermal
python3 bridge_client.py run rf_fdtd
python3 bridge_client.py run autoroute
```
