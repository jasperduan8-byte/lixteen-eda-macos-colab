#!/usr/bin/env python3
"""
Lixteen EDA — macOS Companion & Colab Remote Bridge CLI
-------------------------------------------------------
Zero external dependencies (uses Python 3 stdlib only, works natively on macOS arm64/x64).
Capabilities:
  - pair        Save authenticated Colab tunnel endpoint & token (~/.config/lixteen-eda/colab_backend.json)
  - info        Query Colab host specs + compiled C++20 engine capabilities & 42 MCP tools
  - sync        Incrementally sync local KiCad/Lixteen project files (SHA-256 diff) to Colab
  - run         Submit async C++20 compute jobs (impedance / thermal / rf_fdtd / mcp_selftest) & stream SSE logs
  - mcp-proxy   Expose a local stdio MCP server on macOS backed by the remote Colab gateway
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

CONFIG_PATH = Path.home() / ".config" / "lixteen-eda" / "colab_backend.json"
SYNC_EXTS = {
    ".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_sym",
    ".kicad_mod", ".kicad_prl", ".kicad_dru", ".json", ".cir", ".sp", ".net", ".csv",
}


def load_config(url_override: Optional[str] = None, token_override: Optional[str] = None) -> Dict[str, str]:
    cfg: Dict[str, str] = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if url_override:
        cfg["endpoint"] = url_override.rstrip("/")
    if token_override:
        cfg["token"] = token_override
    if not cfg.get("endpoint") or not cfg.get("token"):
        raise SystemExit("Not paired yet. Run: bridge_client.py pair --url <URL> --token <TOKEN>")
    return cfg


def api_json(cfg: Dict[str, str], method: str, path: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 120) -> Dict[str, Any]:
    url = cfg["endpoint"].rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {cfg['token']}",
            "Content-Type": "application/json",
            "User-Agent": "LixteenEDA-macOS-Bridge/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {e.code} calling {path}: {detail}")


def cmd_pair(args: argparse.Namespace) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    cfg = {"endpoint": args.url.rstrip("/"), "token": args.token}
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.chmod(CONFIG_PATH, 0o600)
    print(f"[OK] Saved Colab backend config to {CONFIG_PATH}")
    res = api_json(cfg, "GET", "/api/v1/info")
    engine = res.get("engine", {})
    print(f"[OK] Connected! Engine v{engine.get('version', '?')}, "
          f"{engine.get('canonical_mcp_tools_count', 0)} MCP tools, "
          f"CPU={res.get('host', {}).get('cpu_count')}, GPU={res.get('host', {}).get('gpu', {}).get('available')}")


def cmd_info(args: argparse.Namespace) -> None:
    cfg = load_config(args.url, args.token)
    res = api_json(cfg, "GET", "/api/v1/info")
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_sync(args: argparse.Namespace) -> None:
    cfg = load_config(args.url, args.token)
    root = Path(args.project_dir).resolve()
    if not root.is_dir():
        raise SystemExit(f"Project directory not found: {root}")

    ws_id = args.workspace_id or root.name.replace(" ", "_")
    manifest: List[Dict[str, Any]] = []
    file_map: Dict[str, Path] = {}

    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in SYNC_EXTS:
            continue
        rel = p.relative_to(root).as_posix()
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        manifest.append({"rel_path": rel, "sha256": digest})
        file_map[rel] = p

    # Phase 1: send hashes only to discover changed files
    probe = api_json(cfg, "POST", f"/api/v1/workspaces/{ws_id}/sync", {"files": manifest})
    need = probe.get("need_upload", [])
    if not need:
        print(f"[OK] Workspace '{ws_id}' already up-to-date ({len(probe.get('skipped_unchanged', []))} unchanged).")
        return

    # Phase 2: upload only changed files
    uploads = []
    for rel in need:
        raw = file_map[rel].read_bytes()
        uploads.append({
            "rel_path": rel,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content_b64": base64.b64encode(raw).decode("ascii"),
        })
    res = api_json(cfg, "POST", f"/api/v1/workspaces/{ws_id}/sync", {"files": uploads})
    print(f"[OK] Synced workspace '{ws_id}': uploaded={len(res.get('updated', []))}, "
          f"unchanged={len(probe.get('skipped_unchanged', []))}")


def cmd_run(args: argparse.Namespace) -> None:
    cfg = load_config(args.url, args.token)
    params = json.loads(args.params) if args.params else {}
    submitted = api_json(cfg, "POST", "/api/v1/jobs", {
        "job_type": args.job_type,
        "workspace_id": args.workspace_id,
        "params": params,
    })
    job_id = submitted["job_id"]
    print(f"[JOB] Submitted {job_id} ({args.job_type}) -> streaming Colab SSE events...", file=sys.stderr)

    url = cfg["endpoint"].rstrip("/") + f"/api/v1/jobs/{job_id}/events"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {cfg['token']}"})
    final_result = None
    with urllib.request.urlopen(req, timeout=600) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data: "):
                continue
            evt = json.loads(line[len("data: "):])
            if evt.get("type") == "log":
                print(f"  [{evt.get('progress_pct', 0):3d}%] {evt.get('line')}", file=sys.stderr)
            elif evt.get("type") == "done":
                if evt.get("status") != "completed":
                    raise SystemExit(f"[FAIL] Job {job_id} failed: {evt.get('error')}")
                final_result = evt.get("result")
                break

    if args.out:
        Path(args.out).write_text(json.dumps(final_result, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[OK] Wrote result to {args.out}", file=sys.stderr)
    print(json.dumps(final_result, indent=2, ensure_ascii=False))


def cmd_mcp_proxy(args: argparse.Namespace) -> None:
    """Stdio MCP proxy for macOS IDEs / Lixteen Agent Pane -> Colab HTTPS JSON-RPC."""
    cfg = load_config(args.url, args.token)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        if req.get("id") is None:
            continue  # JSON-RPC notification
        resp = api_json(cfg, "POST", "/api/v1/mcp/rpc", req)
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Lixteen EDA macOS <-> Colab Remote Bridge CLI")
    parser.add_argument("--url", help="Override Colab endpoint URL")
    parser.add_argument("--token", help="Override Bearer token")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pair = sub.add_parser("pair", help="Save Colab endpoint & token and verify connection")
    p_pair.add_argument("--url", required=True)
    p_pair.add_argument("--token", required=True)
    p_pair.set_defaults(func=cmd_pair)

    p_info = sub.add_parser("info", help="Query remote Colab C++20 engine info")
    p_info.set_defaults(func=cmd_info)

    p_sync = sub.add_parser("sync", help="Incrementally sync KiCad/Lixteen project to Colab")
    p_sync.add_argument("project_dir")
    p_sync.add_argument("--workspace-id")
    p_sync.set_defaults(func=cmd_sync)

    p_run = sub.add_parser("run", help="Submit async C++20 solver job to Colab and stream result")
    p_run.add_argument(
        "job_type",
        choices=["impedance", "thermal", "rf_fdtd", "si", "pi", "ngspice", "autoroute", "mcp_selftest", "selftest_posix"],
    )
    p_run.add_argument("--workspace-id")
    p_run.add_argument("--params", default="{}", help="JSON parameters object")
    p_run.add_argument("--out", help="Optional path to save output JSON")
    p_run.set_defaults(func=cmd_run)

    p_mcp = sub.add_parser("mcp-proxy", help="Run local stdio MCP proxy forwarding to Colab")
    p_mcp.set_defaults(func=cmd_mcp_proxy)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
