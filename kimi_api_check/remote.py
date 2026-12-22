"""Remote sync, secure SSH execution on knl-pc (API key via stdin only), live sanitized progress & artifact pull."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tarfile
import io
from pathlib import Path
from typing import List, Optional

from .redaction import Redactor


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def sync_repo_to_remote(host: str = "knl-pc", remote_dir: str = "~/work/kimi-api-check") -> None:
    """Stream-sync local kimi-api-check code to knl-pc without touching runs/ or .git/."""
    root = _repo_root()
    buf = io.BytesIO()
    exclude_dirs = {".git", "runs", "__pycache__", ".pytest_cache", ".venv", "venv"}
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if any(part in exclude_dirs for part in rel.parts):
                continue
            if p.suffix in (".pyc", ".pyo"):
                continue
            tf.add(p, arcname=str(rel), recursive=False)
    tar_bytes = buf.getvalue()

    remote_cmd = f"mkdir -p {remote_dir} && tar -xzf - -C {remote_dir}"
    proc = subprocess.run(["ssh", host, remote_cmd], input=tar_bytes, capture_output=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"同步代码到 {host}:{remote_dir} 失败: {proc.stderr.decode('utf-8', errors='replace')}")


def pull_run_dir_from_remote(
    host: str,
    remote_run_dir: str,
    local_out_dir: Path,
) -> Path:
    """Pull remote run artifacts (run.json, events.jsonl, report.md/html/pdf) back locally via tar stream."""
    local_out_dir.mkdir(parents=True, exist_ok=True)
    remote_cmd = f"tar -czf - -C {shlex.quote(remote_run_dir)} ."
    proc = subprocess.run(["ssh", host, remote_cmd], capture_output=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"拉取远端产物失败: {proc.stderr.decode('utf-8', errors='replace')}")
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:gz") as tf:
        tf.extractall(path=local_out_dir)
    return local_out_dir


def run_remote_verify(
    *,
    host: str,
    remote_dir: str,
    api_key: str,
    verify_args: List[str],
    local_runs_root: Path,
    run_id: str,
    sync_first: bool = True,
) -> Path:
    """Sync code to knl-pc, execute verify remotely passing KIMI_API_KEY strictly via stdin, stream logs, pull back."""
    redactor = Redactor(secrets=[api_key])
    if sync_first:
        print(f"[remote] 正在同步 kimi-api-check 至 {host}:{remote_dir} ...", flush=True)
        sync_repo_to_remote(host=host, remote_dir=remote_dir)

    remote_out_dir = f"{remote_dir}/runs/{run_id}"
    quoted_args = " ".join(shlex.quote(a) for a in verify_args)
    remote_cmd = (
        f"cd {remote_dir} && "
        f"python3 kimi_check.py verify --api-key-stdin --node-label {shlex.quote(host)} "
        f"--out-dir {remote_out_dir} {quoted_args}"
    )

    print(f"[remote] 正在远端 {host} 执行验证（API Key 仅经 SSH stdin 内存传入，不落盘、不入进程参数）...", flush=True)
    proc = subprocess.Popen(
        ["ssh", host, remote_cmd],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None
    # Deliver key strictly over stdin and close stdin immediately
    proc.stdin.write(api_key + "\n")
    proc.stdin.flush()
    proc.stdin.close()

    for line in proc.stdout:
        print(redactor.redact_text(line.rstrip("\n")), flush=True)

    rc = proc.wait()
    if rc != 0:
        print(f"[remote] 远端执行退出码={rc}（若已有产物仍将拉回本地供诊断）", file=sys.stderr, flush=True)

    # Resolve remote ~ path for tar pull
    resolve = subprocess.run(
        ["ssh", host, f"eval echo {remote_out_dir}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    abs_remote_out = resolve.stdout.strip() or remote_out_dir
    local_out_dir = local_runs_root / run_id
    print(f"[remote] 正在拉回报告与原始产物至本地 {local_out_dir} ...", flush=True)
    pull_run_dir_from_remote(host, abs_remote_out, local_out_dir)
    return local_out_dir
