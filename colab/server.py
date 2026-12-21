#!/usr/bin/env python3
"""
Lixteen EDA — Colab Background Compute & MCP Gateway Server
-----------------------------------------------------------
Runs in Google Colab (Ubuntu Linux) as a background daemon behind an authenticated
HTTPS tunnel (Cloudflare Tunnel / ngrok / Tailscale). Bridges the macOS Lixteen EDA
client to the natively compiled C++20 `lixteen-compute-cli` and `lixteen-mcp-server`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import platform
import secrets
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BUILD_DIR = Path(os.environ.get("LIXTEEN_BUILD_DIR", "/home/antigravity/lixteen-macos-colab/build-linux"))
COMPUTE_CLI = Path(os.environ.get("LIXTEEN_COMPUTE_CLI", str(BUILD_DIR / "lixteen-compute-cli")))
MCP_SERVER_BIN = Path(os.environ.get("LIXTEEN_MCP_SERVER", str(BUILD_DIR / "lixteen-mcp-server")))
DATA_ROOT = Path(os.environ.get("LIXTEEN_DATA_ROOT", "/tmp/lixteen_colab_data"))
BRIDGE_CLIENT_PY = Path(os.environ.get(
    "LIXTEEN_BRIDGE_CLIENT_PY",
    str(Path(__file__).resolve().parent.parent / "macos" / "bridge_client.py"),
))
WORKSPACES_DIR = DATA_ROOT / "workspaces"
JOBS_DIR = DATA_ROOT / "jobs"
API_TOKEN = os.environ.get("LIXTEEN_COLAB_TOKEN", "") or secrets.token_urlsafe(32)
MAX_CONCURRENT_JOBS = int(os.environ.get("LIXTEEN_MAX_JOBS", "2"))

WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_SYNC_EXTS = {
    ".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_sym",
    ".kicad_mod", ".kicad_prl", ".kicad_dru", ".json", ".cir", ".sp", ".net", ".csv",
}

app = FastAPI(
    title="Lixteen EDA Colab Compute Gateway",
    version="1.0.19-colab-hybrid",
    docs_url=None,
    redoc_url=None,
)

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


def require_bearer_token(authorization: Optional[str] = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer token",
        )
    provided = authorization[len("Bearer "):].strip()
    if not hmac.compare_digest(provided, API_TOKEN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid Bearer token",
        )


# ---------------------------------------------------------------------------
# Models & Job Store
# ---------------------------------------------------------------------------


class JobSubmitRequest(BaseModel):
    job_type: str = Field(..., description="impedance | thermal | rf_fdtd | si | pi | ngspice | autoroute | mcp_selftest | selftest_posix")
    workspace_id: Optional[str] = None
    params: Dict[str, Any] = Field(default_factory=dict)


class WorkspaceFileEntry(BaseModel):
    rel_path: str
    sha256: str
    content_b64: Optional[str] = None


class WorkspaceSyncRequest(BaseModel):
    files: List[WorkspaceFileEntry]


@dataclass
class ComputeJob:
    job_id: str
    job_type: str
    status: str = "queued"  # queued | running | completed | failed
    workspace_id: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    progress_pct: int = 0
    logs: List[str] = field(default_factory=list)
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


JOBS: Dict[str, ComputeJob] = {}
JOB_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_JOBS)


def _persist_job(job: ComputeJob) -> None:
    job_file = JOBS_DIR / f"{job.job_id}.json"
    tmp = job_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(job), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(job_file)


def _safe_workspace_dir(ws_id: str) -> Path:
    if not ws_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in ws_id):
        raise HTTPException(status_code=400, detail="Invalid workspace_id")
    ws_dir = (WORKSPACES_DIR / ws_id).resolve()
    if not str(ws_dir).startswith(str(WORKSPACES_DIR.resolve())):
        raise HTTPException(status_code=400, detail="Workspace path traversal rejected")
    ws_dir.mkdir(parents=True, exist_ok=True)
    return ws_dir


def _safe_rel_path(ws_dir: Path, rel_path: str) -> Path:
    if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise HTTPException(status_code=400, detail=f"Unsafe relative path: {rel_path}")
    target = (ws_dir / rel_path).resolve()
    if not str(target).startswith(str(ws_dir.resolve())):
        raise HTTPException(status_code=400, detail=f"Path escapes workspace: {rel_path}")
    if target.suffix.lower() not in ALLOWED_SYNC_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported file extension: {target.suffix}")
    return target


def _detect_gpu() -> Dict[str, Any]:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return {"available": False, "device": None}
    try:
        out = subprocess.check_output(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            timeout=3,
            text=True,
        ).strip()
        return {"available": bool(out), "device": out}
    except Exception:
        return {"available": False, "device": None}


async def _run_cpp_subprocess(args: List[str], stdin_payload: Optional[str] = None, timeout_s: int = 300) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if stdin_payload is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(stdin_payload.encode("utf-8") if stdin_payload is not None else None),
            timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", f"Process timed out after {timeout_s}s"
    return proc.returncode or 0, stdout_b.decode("utf-8", errors="replace"), stderr_b.decode("utf-8", errors="replace")


COMPUTE_CLI_JOBS = {"impedance", "thermal", "rf_fdtd", "si", "pi", "ngspice", "autoroute", "selftest_posix"}


async def _execute_job(job: ComputeJob) -> None:
    async with JOB_SEMAPHORE:
        job.status = "running"
        job.started_at = time.time()
        job.progress_pct = 15
        job.logs.append(f"[{time.strftime('%H:%M:%S')}] Starting C++20 job: {job.job_type}")
        _persist_job(job)

        try:
            if job.job_type in COMPUTE_CLI_JOBS:
                if not COMPUTE_CLI.exists():
                    raise RuntimeError(f"lixteen-compute-cli not found at {COMPUTE_CLI}")
                job.progress_pct = 40
                job.logs.append(f"[{time.strftime('%H:%M:%S')}] Invoking {COMPUTE_CLI.name} {job.job_type}")
                _persist_job(job)

                stdin_data = None if job.job_type == "selftest_posix" else json.dumps(job.params)
                rc, out, err = await _run_cpp_subprocess(
                    [str(COMPUTE_CLI), job.job_type],
                    stdin_payload=stdin_data,
                    timeout_s=300,
                )
                if rc != 0:
                    raise RuntimeError(f"Solver exited with rc={rc}: {err.strip() or out.strip()}")
                job.result = json.loads(out)
                job.progress_pct = 100
                job.status = "completed"
                job.logs.append(f"[{time.strftime('%H:%M:%S')}] Completed successfully")

            elif job.job_type == "mcp_selftest":
                if not MCP_SERVER_BIN.exists():
                    raise RuntimeError(f"lixteen-mcp-server not found at {MCP_SERVER_BIN}")
                job.progress_pct = 50
                rc, out, err = await _run_cpp_subprocess([str(MCP_SERVER_BIN), "--self-test"], timeout_s=30)
                if rc != 0:
                    raise RuntimeError(f"MCP self-test failed (rc={rc}): {err.strip() or out.strip()}")
                job.result = {"ok": True, "stdout": out.strip()}
                job.progress_pct = 100
                job.status = "completed"
                job.logs.append(f"[{time.strftime('%H:%M:%S')}] {out.strip()}")

            else:
                raise ValueError(f"Unsupported job_type: {job.job_type}")

        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.logs.append(f"[{time.strftime('%H:%M:%S')}] ERROR: {exc}")
        finally:
            job.finished_at = time.time()
            _persist_job(job)


# ---------------------------------------------------------------------------
# Endpoints (Web Console UI for macOS Browser + API)
# ---------------------------------------------------------------------------

WEB_CONSOLE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Lixteen EDA · macOS ↔ Colab 混合云控制台</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --border:#30363d; --fg:#e6edf3; --muted:#8b949e; --accent:#2f81f7; --ok:#3fb950; --err:#f85149; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Inter",sans-serif; background:var(--bg); color:var(--fg); line-height:1.5; }
  header { padding:16px 24px; border-bottom:1px solid var(--border); display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; background:rgba(22,27,34,.85); backdrop-filter:blur(12px); position:sticky; top:0; }
  h1 { margin:0; font-size:17px; font-weight:600; display:flex; align-items:center; gap:10px; }
  .pill { font-size:12px; padding:2px 8px; border-radius:999px; background:#1f2937; color:#79c0ff; border:1px solid var(--border); }
  .auth { display:flex; gap:8px; align-items:center; }
  input, textarea, select { background:#0d1117; color:var(--fg); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12.5px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:8px 14px; font-size:13px; font-weight:500; cursor:pointer; }
  button.sec { background:#21262d; border:1px solid var(--border); color:var(--fg); }
  button:disabled { opacity:.5; cursor:not-allowed; }
  main { max-width:1180px; margin:20px auto; padding:0 20px 40px; display:grid; grid-template-columns:340px 1fr; gap:18px; }
  @media (max-width:860px){ main { grid-template-columns:1fr; } }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }
  .card h2 { margin:0 0 12px; font-size:14px; color:#c9d1d9; }
  .grid-btns { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-bottom:12px; }
  .grid-btns button { text-align:left; padding:10px; background:#21262d; border:1px solid var(--border); }
  .grid-btns button.active { border-color:var(--accent); background:#13233a; color:#79c0ff; }
  pre { margin:0; padding:12px; background:#090c10; border:1px solid var(--border); border-radius:8px; overflow:auto; font-size:12px; max-height:540px; white-space:pre-wrap; word-break:break-word; }
  .status { font-size:12.5px; color:var(--muted); margin-bottom:10px; display:flex; justify-content:space-between; }
  .ok { color:var(--ok); } .err { color:var(--err); }
  .hint { font-size:12px; color:var(--muted); margin-top:10px; }
</style>
</head>
<body>
<header>
  <h1>Lixteen EDA <span class="pill">macOS ↔ Colab C++20 后台</span></h1>
  <div class="auth">
    <input id="tok" type="password" placeholder="粘贴 Colab Bearer Token" style="width:260px" />
    <button onclick="connectInfo()">连接校验</button>
  </div>
</header>
<main>
  <section class="card">
    <h2>1. 选择 C++20 仿真 / 计算引擎</h2>
    <div class="grid-btns" id="jobs"></div>
    <h2>2. JSON 参数</h2>
    <textarea id="params" rows="10" style="width:100%"></textarea>
    <div style="display:flex;gap:8px;margin-top:10px;">
      <button id="runBtn" onclick="runJob()" style="flex:1">在 Colab 后台运行</button>
      <button class="sec" onclick="listMcp()">查看 42 个 MCP 工具</button>
    </div>
    <p class="hint">提示：URL 中 <code>#token=...</code> 仅在本地浏览器读取，不会经过 HTTP 日志。也可在 macOS 终端运行 <code>bridge_client.py</code> 同步本地 KiCad 工程。</p>
  </section>
  <section class="card">
    <div class="status">
      <span id="hostMeta">未连接 — 请点击右上角「连接校验」</span>
      <span id="runState"></span>
    </div>
    <h2>实时 SSE 日志与 C++20 计算结果</h2>
    <pre id="out">等待执行任务...</pre>
  </section>
</main>
<script>
const PRESETS = {
  impedance: { label: "阻抗综合", params: { is_differential: true, target_ohms: 90.0, preferred_gap_mm: 0.15 } },
  ngspice:   { label: "ngspice 电路仿真", params: { netlist: "* RC Step\\nV1 in 0 PULSE(0 3.3 0 1n 1n 50u 100u)\\nR1 in out 1k\\nC1 out 0 10n\\n.end\\n", commands: ["tran 0.5u 50u"], vectors: ["time","v(in)","v(out)"] } },
  si:        { label: "SI 信号完整性", params: { target_net: "DDR4_DQ0", bit_rate_gbps: 2.4, length_mm: 40.0, via_stub_mm: 0.4 } },
  pi:        { label: "PI 电源完整性", params: { power_net: "+3V3", nominal_voltage_v: 3.3, total_load_a: 3.0, grid_nx: 28, grid_ny: 20 } },
  thermal:   { label: "3D 热仿真 FVM", params: { board_w_mm: 60, board_h_mm: 40, power_w: 2.0, grid_nx: 24, grid_ny: 16 } },
  rf_fdtd:   { label: "3D 电磁 RF-FDTD", params: { topology: "ifa_24ghz", fdtd_steps: 320, cell_mm: 2.0 } },
  autoroute: { label: "PCB 自动布线", params: { board_w_mm: 40, board_h_mm: 30, grid_step_mm: 0.25 } },
  selftest_posix: { label: "POSIX / 依赖自检", params: {} }
};
let activeJob = "ngspice";

function init() {
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  if (hash.get("token")) {
    document.getElementById("tok").value = hash.get("token");
    history.replaceState(null, "", location.pathname);
  }
  const box = document.getElementById("jobs");
  for (const [k, v] of Object.entries(PRESETS)) {
    const b = document.createElement("button");
    b.textContent = v.label;
    b.dataset.key = k;
    b.onclick = () => selectJob(k);
    box.appendChild(b);
  }
  selectJob(activeJob);
  if (document.getElementById("tok").value) connectInfo();
}
function selectJob(k) {
  activeJob = k;
  document.querySelectorAll("#jobs button").forEach(b => b.classList.toggle("active", b.dataset.key === k));
  document.getElementById("params").value = JSON.stringify(PRESETS[k].params, null, 2);
}
function authHeaders() {
  return { "Authorization": "Bearer " + document.getElementById("tok").value.trim(), "Content-Type": "application/json" };
}
async function connectInfo() {
  const out = document.getElementById("out");
  const meta = document.getElementById("hostMeta");
  try {
    const r = await fetch("/api/v1/info", { headers: authHeaders() });
    if (!r.ok) throw new Error("HTTP " + r.status + " " + await r.text());
    const d = await r.json();
    const eng = d.engine || {};
    meta.innerHTML = `<span class="ok">● 已连接</span> · v${eng.version || "?"} · CPU=${d.host.cpu_count} · GPU=${d.host.gpu.available ? d.host.gpu.device : "无"} · ngspice=${eng.ngspice_available} · libcurl=${eng.libcurl_enabled}`;
    out.textContent = JSON.stringify(d, null, 2);
  } catch (e) {
    meta.innerHTML = `<span class="err">● 连接失败</span>: ${e.message}`;
  }
}
async function listMcp() {
  const out = document.getElementById("out");
  const r = await fetch("/api/v1/mcp/rpc", {
    method: "POST", headers: authHeaders(),
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} })
  });
  out.textContent = JSON.stringify(await r.json(), null, 2);
}
async function runJob() {
  const out = document.getElementById("out");
  const st = document.getElementById("runState");
  const btn = document.getElementById("runBtn");
  btn.disabled = true;
  st.textContent = "提交中...";
  out.textContent = "";
  try {
    const params = JSON.parse(document.getElementById("params").value || "{}");
    const r = await fetch("/api/v1/jobs", {
      method: "POST", headers: authHeaders(),
      body: JSON.stringify({ job_type: activeJob, params })
    });
    if (!r.ok) throw new Error("HTTP " + r.status + " " + await r.text());
    const { job_id } = await r.json();
    st.textContent = "运行中: " + job_id;
    const evResp = await fetch(`/api/v1/jobs/${job_id}/events`, { headers: authHeaders() });
    const reader = evResp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\\n\\n");
      buf = parts.pop();
      for (const p of parts) {
        if (!p.startsWith("data: ")) continue;
        const evt = JSON.parse(p.slice(6));
        if (evt.type === "log") {
          out.textContent += `[${evt.progress_pct}%] ${evt.line}\\n`;
        } else if (evt.type === "done") {
          st.innerHTML = evt.status === "completed" ? '<span class="ok">已完成</span>' : '<span class="err">失败</span>';
          out.textContent += "\\n=== RESULT ===\\n" + JSON.stringify(evt.result || evt.error, null, 2);
        }
      }
    }
  } catch (e) {
    st.innerHTML = '<span class="err">异常</span>';
    out.textContent = String(e);
  } finally {
    btn.disabled = false;
  }
}
init();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def web_console() -> HTMLResponse:
    return HTMLResponse(WEB_CONSOLE_HTML)


@app.get("/download/bridge_client.py", response_class=PlainTextResponse)
async def download_bridge_client() -> PlainTextResponse:
    if not BRIDGE_CLIENT_PY.exists():
        raise HTTPException(status_code=404, detail="bridge_client.py not found on server")
    return PlainTextResponse(BRIDGE_CLIENT_PY.read_text(encoding="utf-8"), media_type="text/x-python")


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "lixteen-eda-colab-gateway",
        "compute_cli_ready": COMPUTE_CLI.exists(),
        "mcp_server_ready": MCP_SERVER_BIN.exists(),
        "uptime_epoch": int(time.time()),
    }


@app.get("/api/v1/info", dependencies=[Depends(require_bearer_token)])
async def info() -> Dict[str, Any]:
    engine_info: Dict[str, Any] = {"ok": False}
    if COMPUTE_CLI.exists():
        rc, out, err = await _run_cpp_subprocess([str(COMPUTE_CLI), "info"], timeout_s=15)
        if rc == 0:
            engine_info = json.loads(out)
        else:
            engine_info = {"ok": False, "error": err.strip()}

    return {
        "ok": True,
        "host": {
            "os": platform.platform(),
            "arch": platform.machine(),
            "cpu_count": os.cpu_count(),
            "gpu": _detect_gpu(),
            "data_root": str(DATA_ROOT),
        },
        "engine": engine_info,
    }


@app.post("/api/v1/workspaces/{ws_id}/sync", dependencies=[Depends(require_bearer_token)])
async def sync_workspace(ws_id: str, req: WorkspaceSyncRequest) -> Dict[str, Any]:
    ws_dir = _safe_workspace_dir(ws_id)
    updated: List[str] = []
    skipped: List[str] = []
    need_upload: List[str] = []

    for entry in req.files:
        target = _safe_rel_path(ws_dir, entry.rel_path)
        existing_hash = None
        if target.exists():
            existing_hash = hashlib.sha256(target.read_bytes()).hexdigest()

        if existing_hash == entry.sha256:
            skipped.append(entry.rel_path)
            continue

        if entry.content_b64 is None:
            need_upload.append(entry.rel_path)
            continue

        raw = base64.b64decode(entry.content_b64)
        actual_hash = hashlib.sha256(raw).hexdigest()
        if actual_hash != entry.sha256:
            raise HTTPException(
                status_code=400,
                detail=f"SHA-256 mismatch for {entry.rel_path}: expected {entry.sha256}, got {actual_hash}",
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        updated.append(entry.rel_path)

    return {
        "ok": True,
        "workspace_id": ws_id,
        "updated": updated,
        "skipped_unchanged": skipped,
        "need_upload": need_upload,
    }


@app.post("/api/v1/jobs", dependencies=[Depends(require_bearer_token)])
async def submit_job(req: JobSubmitRequest) -> Dict[str, Any]:
    job_id = f"lxj_{uuid.uuid4().hex[:12]}"
    job = ComputeJob(
        job_id=job_id,
        job_type=req.job_type,
        workspace_id=req.workspace_id,
        params=req.params,
    )
    JOBS[job_id] = job
    _persist_job(job)
    asyncio.create_task(_execute_job(job))
    return {"ok": True, "job_id": job_id, "status": job.status}


@app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(require_bearer_token)])
async def get_job(job_id: str) -> Dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        job_file = JOBS_DIR / f"{job_id}.json"
        if job_file.exists():
            return json.loads(job_file.read_text(encoding="utf-8"))
        raise HTTPException(status_code=404, detail="Job not found")
    return asdict(job)


@app.get("/api/v1/jobs/{job_id}/events", dependencies=[Depends(require_bearer_token)])
async def stream_job_events(job_id: str) -> StreamingResponse:
    if job_id not in JOBS:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_gen() -> AsyncGenerator[str, None]:
        last_log_idx = 0
        while True:
            job = JOBS[job_id]
            while last_log_idx < len(job.logs):
                payload = json.dumps({"type": "log", "line": job.logs[last_log_idx], "progress_pct": job.progress_pct})
                yield f"data: {payload}\n\n"
                last_log_idx += 1
            if job.status in ("completed", "failed"):
                final_payload = json.dumps({
                    "type": "done",
                    "status": job.status,
                    "progress_pct": job.progress_pct,
                    "result": job.result,
                    "error": job.error,
                })
                yield f"data: {final_payload}\n\n"
                break
            await asyncio.sleep(0.15)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.post("/api/v1/mcp/rpc", dependencies=[Depends(require_bearer_token)])
async def mcp_jsonrpc(request: Request) -> JSONResponse:
    """
    Remote MCP JSON-RPC 2.0 endpoint for macOS clients (Lixteen Workbench / Claude / Cursor).
    Supports `initialize`, `tools/list`, and headless compute `tools/call` routing.
    """
    body = await request.json()
    rpc_id = body.get("id")
    method = body.get("method", "")

    if method == "initialize":
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "lixteen-eda-colab-mcp", "version": "1.0.19"},
                "capabilities": {"tools": {}},
            },
        })

    if method == "tools/list":
        if not COMPUTE_CLI.exists():
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32000, "message": "compute CLI missing"}})
        rc, out, _ = await _run_cpp_subprocess([str(COMPUTE_CLI), "info"], timeout_s=15)
        if rc != 0:
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32000, "message": "failed to query tools"}})
        meta = json.loads(out)
        tools = [
            {
                "name": t["name"],
                "description": f"Lixteen EDA tool ({'mutates design' if t['mutates_design'] else 'read/compute'})",
                "inputSchema": {"type": "object", "properties": {}},
            }
            for t in meta.get("canonical_mcp_tools", [])
        ]
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": tools}})

    if method == "tools/call":
        params = body.get("params") or {}
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        tool_to_cmd = {
            "sim_run_thermal_analysis": "thermal",
            "sim_run_rf_antenna_analysis": "rf_fdtd",
            "sim_run_si_analysis": "si",
            "sim_run_pi_analysis": "pi",
            "sim_run_ngspice": "ngspice",
            "pcb_autoroute_nets": "autoroute",
            "calc_impedance": "impedance",
        }
        if tool_name in tool_to_cmd and COMPUTE_CLI.exists():
            rc, out, err = await _run_cpp_subprocess(
                [str(COMPUTE_CLI), tool_to_cmd[tool_name]],
                stdin_payload=json.dumps(arguments),
                timeout_s=300,
            )
            ok = rc == 0
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "isError": not ok,
                    "content": [{"type": "text", "text": out if ok else err}],
                },
            })
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "isError": True,
                "content": [{
                    "type": "text",
                    "text": json.dumps({
                        "ok": False,
                        "tool": tool_name,
                        "hint": "Interactive canvas tools execute on the local macOS Lixteen Workbench; compute tools execute on Colab.",
                    }),
                }],
            },
        })

    return JSONResponse({
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    })


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("LIXTEEN_COLAB_PORT", "8765"))
    host = os.environ.get("LIXTEEN_COLAB_HOST", "127.0.0.1")
    print(f"[Lixteen Colab Gateway] Listening on http://{host}:{port}")
    print(f"[Lixteen Colab Gateway] COMPUTE_CLI={COMPUTE_CLI} (exists={COMPUTE_CLI.exists()})")
    print(f"[Lixteen Colab Gateway] MCP_SERVER={MCP_SERVER_BIN} (exists={MCP_SERVER_BIN.exists()})")
    uvicorn.run(app, host=host, port=port, log_level="info")
