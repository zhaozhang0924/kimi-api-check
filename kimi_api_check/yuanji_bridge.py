"""Integration bridge with yuanji-sla-benchmark (`yuanji-bench`) for `arxivmath` evaluation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .http_client import join_url
from .redaction import Redactor


def detect_yuanji_repo(explicit_dir: Optional[str] = None) -> Dict[str, Any]:
    """Detect yuanji-sla-benchmark repo and `yuanji-bench` CLI readiness on the current host."""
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
    shim = shutil.which("yuanji-bench") or (
        str(Path.home() / ".local" / "bin" / "yuanji-bench")
        if (Path.home() / ".local" / "bin" / "yuanji-bench").is_file()
        else None
    )
    for p in candidates:
        cli = p / "thvv" / "cli.py"
        if cli.exists():
            return {
                "found": True,
                "repo_dir": str(p),
                "cli_path": str(cli),
                "shim_path": shim,
                "venv_ready": (p / ".venv" / "bin" / "python").exists(),
                "eval_venv_ready": (p / ".venv-eval" / "bin" / "python").exists(),
            }
    return {
        "found": False,
        "repo_dir": None,
        "cli_path": None,
        "shim_path": shim,
        "venv_ready": False,
        "eval_venv_ready": False,
    }


def _normalize_pct_score(raw: float) -> float:
    """Normalize evalscope 0..1 accuracy (e.g. 0.6480) or 0..100 percentage (e.g. 64.7959) to 0..100."""
    if 0.0 <= raw <= 1.0:
        return round(raw * 100.0, 4)
    return round(raw, 4)


def parse_arxivmath_eval(path_or_dir: str) -> Dict[str, Any]:
    """Parse `yuanji-bench eval bench arxivmath` outputs (eval_summary.json / all_eval_summary.json / reports)."""
    p = Path(path_or_dir).expanduser()
    if not p.exists():
        return {"available": False, "error": f"未找到路径: {path_or_dir}"}

    summary_file: Optional[Path] = None
    if p.is_file():
        summary_file = p
    else:
        for pat in (
            "eval_summary.json",
            "arxivmath/eval_summary.json",
            "**/arxivmath/eval_summary.json",
            "**/eval_summary.json",
            "all_eval_summary.json",
        ):
            found = sorted(p.glob(pat), key=lambda x: x.stat().st_mtime, reverse=True)
            if found:
                summary_file = found[0]
                break

    if summary_file is None:
        # Fallback: direct evalscope report JSON under reports/**/arxivmath.json
        found_rep = sorted(p.glob("**/reports/**/arxivmath.json"), key=lambda x: x.stat().st_mtime, reverse=True)
        if found_rep:
            summary_file = found_rep[0]

    if summary_file is None:
        return {"available": False, "error": f"目录中未找到 eval_summary.json / arxivmath.json: {path_or_dir}"}

    data = json.loads(summary_file.read_text(encoding="utf-8"))
    # Unwrap all_eval_summary.json if needed
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        rec = next(
            (r for r in data["results"] if isinstance(r, dict) and "arxiv" in str(r.get("dataset", "")).lower()),
            data["results"][0] if data["results"] else {},
        )
        data = rec if isinstance(rec, dict) else data

    raw_score: Optional[float] = None
    for k in ("score", "arxivmath", "accuracy", "avg_score"):
        v = data.get(k)
        if isinstance(v, (int, float)):
            raw_score = float(v)
            break
    if raw_score is None and isinstance(data.get("metrics"), dict):
        v = data["metrics"].get("score")
        if isinstance(v, (int, float)):
            raw_score = float(v)

    if raw_score is None:
        return {
            "available": False,
            "source_file": summary_file.name,
            "error": f"在 {summary_file.name} 中未找到有效 score 字段",
        }

    score_pct = _normalize_pct_score(raw_score)
    report_v2 = data.get("report_v2")
    # Extract subset scores & perf summary if present (evalscope arxivmath structure)
    subsets: List[Dict[str, Any]] = []
    metrics_obj = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    for m in (metrics_obj.get("metrics") or []):
        if not isinstance(m, dict):
            continue
        for cat in (m.get("categories") or []):
            if not isinstance(cat, dict):
                continue
            for sub in (cat.get("subsets") or []):
                if isinstance(sub, dict) and sub.get("name"):
                    subsets.append(
                        {
                            "name": sub.get("name"),
                            "num": sub.get("num"),
                            "score": _normalize_pct_score(float(sub["score"])) if isinstance(sub.get("score"), (int, float)) else None,
                        }
                    )
    perf_summary = None
    pm = data.get("perf_metrics") or metrics_obj.get("perf_metrics")
    if isinstance(pm, dict) and isinstance(pm.get("summary"), dict):
        perf_summary = pm["summary"]

    return {
        "available": True,
        "executed": True,
        "source_file": summary_file.name,
        "dataset": data.get("dataset") or "arxivmath",
        "success": bool(data.get("success", True)),
        "raw_score": raw_score,
        "score": score_pct,
        "num_samples": data.get("num_samples") or data.get("num") or metrics_obj.get("num"),
        "skipped_count": int(data.get("skipped_count") or 0),
        "elapsed_seconds": data.get("elapsed_seconds"),
        "retries_used": data.get("retries_used", 0),
        "rate_limited": bool(data.get("rate_limited", False)),
        "subsets": subsets,
        "perf_summary": perf_summary,
        "cache_stats": data.get("cache_stats"),
        "throughput_stats": data.get("throughput_stats"),
        "report_v2_name": Path(report_v2).name if report_v2 else None,
        "timestamp": data.get("timestamp"),
    }


def run_yuanji_arxivmath(
    *,
    base_url: str,
    chat_path: str,
    api_key: str,
    model: str,
    yuanji_dir: Optional[str] = None,
    provider: str = "vendor",
    limit: Optional[int] = None,
    repeats: int = 1,
    eval_batch_size: int = 15,
    redactor: Optional[Redactor] = None,
    timeout_s: int = 7200,
) -> Dict[str, Any]:
    """Invoke `yuanji-bench eval bench arxivmath` passing API_KEY strictly via environment variable."""
    info = detect_yuanji_repo(yuanji_dir)
    if not info["found"]:
        return {"available": False, "executed": False, "error": "未在本机检测到 yuanji-sla-benchmark 仓库"}
    if not info["eval_venv_ready"]:
        return {
            "available": False,
            "executed": False,
            "error": "检测到 yuanji-sla-benchmark 但 .venv-eval 尚未初始化（请先执行 bash thvv/quickstart.sh setup --with-eval）",
        }

    full_url = join_url(base_url, chat_path)
    results_dir = Path(info["repo_dir"]) / "thvv" / "eval" / "results"
    before = {p.name for p in results_dir.glob("*")} if results_dir.exists() else set()

    env = dict(os.environ)
    env.update(
        {
            "API_URL": full_url,
            "API_KEY": api_key,
            "MODEL_NAME": model,
            "PROVIDER": provider,
            "PROTOCOL": "openai",
        }
    )

    if info.get("shim_path"):
        cmd = [info["shim_path"], "eval", "bench", "arxivmath"]
    else:
        cmd = ["python3", info["cli_path"], "eval", "bench", "arxivmath"]

    cmd.extend(["--repeats", str(repeats), "--eval_batch_size", str(eval_batch_size)])
    if limit is not None and limit > 0:
        cmd.extend(["--limit", str(limit)])

    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
    except Exception as exc:
        msg = redactor.redact_text(str(exc)) if redactor else str(exc)
        return {"available": False, "executed": True, "error": f"调用 yuanji-bench eval bench arxivmath 异常: {msg}"}

    after = (
        sorted(
            [p for p in results_dir.glob("*") if p.name not in before and p.is_dir()],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        if results_dir.exists()
        else []
    )
    for cand in after:
        parsed = parse_arxivmath_eval(str(cand))
        if parsed.get("available"):
            parsed["exit_code"] = proc.returncode
            parsed["eval_run_dir_name"] = cand.name
            return parsed

    tail = (proc.stderr or proc.stdout or "")[-600:]
    if redactor:
        tail = redactor.redact_text(tail)
    return {
        "available": False,
        "executed": True,
        "exit_code": proc.returncode,
        "error": f"yuanji-bench eval 执行完成(exit={proc.returncode})但未找到有效 eval_summary.json: {tail}",
    }
