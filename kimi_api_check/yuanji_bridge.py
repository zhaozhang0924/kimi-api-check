"""Seamless integration bridge with yuanji-sla-benchmark (THVV) on knl-pc."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .http_client import join_url
from .redaction import Redactor


def detect_yuanji_repo(explicit_dir: Optional[str] = None) -> Dict[str, Any]:
    """Detect yuanji-sla-benchmark repo and venv readiness on the current host."""
    candidates: List[Path] = []
    if explicit_dir:
        candidates.append(Path(explicit_dir).expanduser())
    candidates.extend(
        [
            Path.home() / "work" / "yuanji-sla-benchmark",
            Path("/home/ubuntu/work/zhangzhao/work/yuanji-sla-benchmark"),
            Path.cwd().parent / "yuanji-sla-benchmark",
        ]
    )
    for p in candidates:
        cli = p / "thvv" / "cli.py"
        if cli.exists():
            venv_py = p / ".venv" / "bin" / "python"
            return {
                "found": True,
                "repo_dir": str(p),
                "cli_path": str(cli),
                "venv_ready": venv_py.exists(),
                "eval_venv_ready": (p / ".venv-eval" / "bin" / "python").exists(),
            }
    return {"found": False, "repo_dir": None, "cli_path": None, "venv_ready": False, "eval_venv_ready": False}


def parse_yuanji_summary(summary_path_or_dir: str) -> Dict[str, Any]:
    """Parse an existing yuanji-sla-benchmark perf_summary.json (or result directory)."""
    p = Path(summary_path_or_dir).expanduser()
    if p.is_dir():
        cand = p / "perf_summary.json"
        if cand.exists():
            p = cand
        else:
            found = sorted(p.glob("**/perf_summary.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if not found:
                return {"available": False, "error": f"目录中未找到 perf_summary.json: {summary_path_or_dir}"}
            p = found[0]
    if not p.exists():
        return {"available": False, "error": f"未找到文件: {summary_path_or_dir}"}

    data = json.loads(p.read_text(encoding="utf-8"))
    overall = data.get("overall") or {}
    rows_raw = data.get("results") or []
    rows: List[Dict[str, Any]] = []
    for r in rows_raw:
        if not isinstance(r, dict):
            continue
        rows.append(
            {
                "bucket": r.get("bucket"),
                "parallel": r.get("parallel"),
                "success_rate_pct": round(float(r.get("success_rate", 0.0)) * 100.0, 2),
                "ttft_avg_ms": round(float(r["ttft_avg_s"]) * 1000.0, 2) if r.get("ttft_avg_s") is not None else None,
                "ttft_p50_ms": round(float(r["ttft_p50_s"]) * 1000.0, 2) if r.get("ttft_p50_s") is not None else None,
                "ttft_p90_ms": round(float(r["ttft_p90_s"]) * 1000.0, 2) if r.get("ttft_p90_s") is not None else None,
                "itl_p50_ms": round(float(r["itl_p50_s"]) * 1000.0, 2) if r.get("itl_p50_s") is not None else None,
                "rate_avg_tps": r.get("rate_avg_tps"),
                "output_tps": r.get("output_tps"),
                "output_tpm": r.get("output_tpm"),
                "cache_hit_pct": round(float(r["cache_hit_ratio"]) * 100.0, 2) if r.get("cache_hit_ratio") is not None else None,
                "sla_pass": r.get("sla_pass"),
                "sla_violations": r.get("sla_violations") or [],
            }
        )

    scenario_check = None
    sc_path = p.parent / "scenario_check.json"
    if sc_path.exists():
        try:
            scenario_check = json.loads(sc_path.read_text(encoding="utf-8"))
        except Exception:
            scenario_check = None

    return {
        "available": True,
        "source_path": p.name,
        "model": data.get("model"),
        "admission_model": data.get("admission_model"),
        "admission_ratio": data.get("admission_ratio"),
        "overall": {
            "total_groups": overall.get("total_groups"),
            "total_requests": overall.get("total_requests"),
            "success_requests": overall.get("success_requests"),
            "failed_requests": overall.get("failed_requests"),
            "success_rate_pct": round(float(overall.get("success_rate", 0.0)) * 100.0, 2) if overall.get("success_rate") is not None else None,
            "sla_pass": overall.get("sla_pass"),
            "sla_failed_groups": overall.get("sla_failed_groups"),
            "failure_reasons": overall.get("failure_reasons") or {},
        },
        "results": rows,
        "scenario_check": scenario_check,
        "revenue": data.get("revenue"),
    }


def run_yuanji_benchmark(
    *,
    base_url: str,
    chat_path: str,
    api_key: str,
    model: str,
    yuanji_dir: Optional[str] = None,
    buckets: str = "1k 16k 64k",
    concurrency: str = "1 4 8",
    admission_model: str = "kimi-k3.1-pro",
    redactor: Optional[Redactor] = None,
) -> Dict[str, Any]:
    """Invoke yuanji-sla-benchmark on knl-pc passing API_KEY strictly via env (not argv)."""
    info = detect_yuanji_repo(yuanji_dir)
    if not info["found"]:
        return {"available": False, "executed": False, "reason": "未在本机检测到 yuanji-sla-benchmark 仓库"}
    if not info["venv_ready"]:
        return {
            "available": False,
            "executed": False,
            "repo_found": True,
            "reason": "检测到 yuanji-sla-benchmark 但尚未初始化 .venv（可在 knl-pc 执行 bash ~/work/yuanji-sla-benchmark/thvv/quickstart.sh setup 后启用）",
        }

    full_url = join_url(base_url, chat_path)
    results_dir = Path(info["repo_dir"]) / "thvv" / "perf" / "results"
    before = {p.name for p in results_dir.glob("*")} if results_dir.exists() else set()

    env = dict(os.environ)
    env.update(
        {
            "API_URL": full_url,
            "API_KEY": api_key,
            "MODEL_NAME": model,
            "PROTOCOL": "openai",
            "BUCKETS": buckets,
            "CONCURRENCY_LADDER": concurrency,
            "ADMISSION_MODEL": admission_model,
            "BUCKET_COOLDOWN": "15",
        }
    )

    cmd = ["python3", info["cli_path"], "perf", "bench-all"]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=3600)
    except Exception as exc:
        msg = redactor.redact_text(str(exc)) if redactor else str(exc)
        return {"available": False, "executed": True, "reason": f"调用 yuanji-sla-benchmark 异常: {msg}"}

    after = sorted(
        [p for p in results_dir.glob("*") if p.name not in before and p.is_dir()],
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    ) if results_dir.exists() else []

    for cand in after:
        if (cand / "perf_summary.json").exists():
            parsed = parse_yuanji_summary(str(cand / "perf_summary.json"))
            parsed["executed"] = True
            parsed["exit_code"] = proc.returncode
            return parsed

    tail = (proc.stderr or proc.stdout or "")[-400:]
    if redactor:
        tail = redactor.redact_text(tail)
    return {
        "available": False,
        "executed": True,
        "exit_code": proc.returncode,
        "reason": f"yuanji-sla-benchmark 执行完成(exit={proc.returncode})但未找到新生成的 perf_summary.json: {tail}",
    }
