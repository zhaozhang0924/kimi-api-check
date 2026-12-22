"""Unified CLI for kimi-api-check: remote-run, verify, report, selftest."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .baselines import DEFAULT_MODEL, PROTOCOL_PATHS, VALIDATION_MODES
from .cases_doc2 import CaseSpec, SMOKE_CASE_IDS, build_doc2_cases
from .cases_protocols import build_doc1_extended_cases, probe_protocols
from .evaluator import evaluate_run
from .http_client import HttpClient
from .mock_server import MockKimiServer
from .monitor import HostMonitor
from .perf_cache import run_cache_ttl_verification, run_stepped_sla_stress, run_ttft_tpot_benchmark
from .redaction import Redactor, verify_no_secret_leak
from .remote import run_remote_verify
from .report import write_all_reports
from .yuanji_bridge import parse_yuanji_summary, run_yuanji_benchmark


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _new_run_id(prefix: str = "kimi") -> str:
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{ts}-{uuid.uuid4().hex[:6]}"


def _parse_headers(header_list: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for h in header_list or []:
        if ":" in h:
            k, v = h.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _read_api_key(args: argparse.Namespace) -> str:
    if getattr(args, "api_key_stdin", False):
        line = sys.stdin.readline()
        return line.strip()
    return (os.environ.get("KIMI_API_KEY") or "").strip()


def _load_arxivmath_score(args: argparse.Namespace) -> Optional[float]:
    if getattr(args, "arxivmath_score", None) is not None:
        return float(args.arxivmath_score)
    jpath = getattr(args, "arxivmath_json", None)
    if jpath:
        data = json.loads(Path(jpath).read_text(encoding="utf-8"))
        for k in ("score", "arxivmath", "accuracy", "avg_score"):
            if k in data and isinstance(data[k], (int, float)):
                return float(data[k])
    return None


def _fmt_token_range(lo: int, hi: int) -> str:
    if hi >= 1_000_000:
        return f"~{lo / 1_000_000:.2f}M - {hi / 1_000_000:.2f}M tokens"
    if hi >= 1_000:
        return f"~{max(1, round(lo / 1_000))}k - {max(1, round(hi / 1_000))}k tokens"
    return f"~{lo} - {hi} tokens"


def resolve_execution_plan(
    *,
    tier: str = "baseline",
    run_all: bool = False,
    protocols_arg: str = "auto",
    with_retest92: Optional[bool] = None,
    with_stress: Optional[bool] = None,
    with_ttft: Optional[bool] = None,
    with_cache: Optional[bool] = None,
    skip_cache: bool = False,
    ttft_mode: Optional[str] = None,
    ttft_samples: Optional[int] = None,
    cache_wait: Optional[float] = None,
    stress_concurrency: Optional[str] = None,
    stress_requests: int = 8,
    yuanji_run: bool = False,
    yuanji_summary: Optional[str] = None,
    token_scale: float = 1.0,
) -> Dict[str, Any]:
    """Resolve preset (--tier / --all) + composable switches into a concrete execution plan."""
    preset = "all" if (run_all or tier == "full") else tier
    preset_defaults: Dict[str, Dict[str, Any]] = {
        "baseline": {"case_suite": "doc1_core", "retest92": False, "ttft_mode": "quick", "ttft_samples": 10, "cache": True, "stress": False},
        "all": {"case_suite": "all", "retest92": True, "ttft_mode": "quick", "ttft_samples": 10, "cache": True, "stress": True},
        "compat-only": {"case_suite": "doc1_core", "retest92": False, "ttft_mode": "skip", "ttft_samples": 0, "cache": False, "stress": False},
        "perf-only": {"case_suite": "none", "retest92": False, "ttft_mode": "quick", "ttft_samples": 10, "cache": True, "stress": False},
        "retest92": {"case_suite": "retest92", "retest92": True, "ttft_mode": "skip", "ttft_samples": 0, "cache": False, "stress": False},
        "smoke": {"case_suite": "smoke", "retest92": False, "ttft_mode": "quick", "ttft_samples": 2, "cache": False, "stress": False},
    }
    if preset not in preset_defaults:
        raise ValueError(f"Unsupported tier/preset: {tier}")
    base = preset_defaults[preset]

    # 1. Case suite & 92-item Doc 2 toggle
    case_suite = str(base["case_suite"])
    retest92_on = bool(base["retest92"])
    if with_retest92 is True:
        retest92_on = True
        case_suite = "retest92" if case_suite == "none" else "all"
    elif with_retest92 is False:
        retest92_on = False
        if case_suite == "all":
            case_suite = "doc1_core"
        elif case_suite == "retest92":
            case_suite = "none"

    suite_counts = {"doc1_core": 44, "all": 115, "retest92": 92, "smoke": len(SMOKE_CASE_IDS), "none": 0}
    case_count = suite_counts[case_suite]
    doc1_core_on = case_suite in ("doc1_core", "all", "smoke")

    # 2. TTFT / TPOT toggle
    if with_ttft is False:
        resolved_ttft_mode = "skip"
    elif with_ttft is True:
        if ttft_mode in ("quick", "full"):
            resolved_ttft_mode = ttft_mode
        else:
            resolved_ttft_mode = base["ttft_mode"] if base["ttft_mode"] != "skip" else "quick"
    elif ttft_mode is not None:
        resolved_ttft_mode = ttft_mode
    else:
        resolved_ttft_mode = str(base["ttft_mode"])

    ttft_on = resolved_ttft_mode != "skip"
    if not ttft_on:
        resolved_ttft_samples = 0
    elif ttft_samples is not None:
        resolved_ttft_samples = int(ttft_samples)
    else:
        resolved_ttft_samples = int(base["ttft_samples"]) if base["ttft_samples"] > 0 else 10

    # 3. Cache 70k toggle
    if skip_cache or with_cache is False:
        cache_on = False
    elif with_cache is True:
        cache_on = True
    else:
        cache_on = bool(base["cache"])
    resolved_cache_wait = float(cache_wait) if cache_wait is not None else 30.0

    # 4. Stepped concurrency SLA stress toggle
    parsed_levels = (
        [int(x.strip()) for x in stress_concurrency.split(",") if x.strip()]
        if stress_concurrency is not None
        else []
    )
    if with_stress is False:
        stress_on = False
        stress_levels: List[int] = []
    elif with_stress is True:
        stress_on = True
        stress_levels = parsed_levels if parsed_levels else [1, 4, 8]
    elif stress_concurrency is not None:
        stress_levels = parsed_levels
        stress_on = bool(stress_levels)
    else:
        stress_on = bool(base["stress"])
        stress_levels = [1, 4, 8] if stress_on else []

    # 5. Dynamic rough estimated token range
    est_lo, est_hi = 200, 400  # protocol connectivity probes
    case_tok_map = {
        "doc1_core": (15_000, 25_000),
        "all": (55_000, 80_000),
        "retest92": (45_000, 65_000),
        "smoke": (6_000, 10_000),
        "none": (0, 0),
    }
    c_lo, c_hi = case_tok_map[case_suite]
    est_lo += c_lo
    est_hi += c_hi

    if ttft_on:
        per_round_in = 180_000 if resolved_ttft_mode == "quick" else 355_000
        buckets_n = 3 if resolved_ttft_mode == "quick" else 5
        ttft_base = int((per_round_in * token_scale + buckets_n * 256) * resolved_ttft_samples)
        est_lo += int(ttft_base * 0.98)
        est_hi += int(ttft_base * 1.10)

    if cache_on:
        cache_base = int(140_000 * token_scale)
        est_lo += int(cache_base * 0.95)
        est_hi += int(cache_base * 1.10)

    if stress_on and stress_levels:
        total_reqs = sum(max(c, stress_requests) for c in stress_levels)
        stress_base = int(total_reqs * (2048 * token_scale + 160))
        est_lo += int(stress_base * 0.90)
        est_hi += int(stress_base * 1.20)

    mode_meta = VALIDATION_MODES.get(preset, {"label": preset, "summary": ""})
    return {
        "preset": preset,
        "raw_tier": tier,
        "all_flag": bool(run_all),
        "preset_label": mode_meta["label"],
        "protocols_arg": protocols_arg,
        "case_suite": case_suite,
        "case_count": case_count,
        "ttft_mode": resolved_ttft_mode,
        "ttft_samples": resolved_ttft_samples,
        "cache_wait_s": resolved_cache_wait,
        "stress_levels": stress_levels,
        "stress_requests": stress_requests,
        "modules": {
            "protocol_probe": True,
            "doc1_core_compat": doc1_core_on,
            "retest92": retest92_on,
            "ttft_tpot": ttft_on,
            "cache_70k": cache_on,
            "stress": stress_on,
            "yuanji_run": bool(yuanji_run),
            "yuanji_summary": bool(yuanji_summary),
        },
        "estimated_tokens_min": est_lo,
        "estimated_tokens_max": est_hi,
        "estimated_tokens_label": _fmt_token_range(est_lo, est_hi),
    }


def format_execution_plan(plan: Dict[str, Any]) -> str:
    """Format a human-readable summary of resolved ON/OFF modules and rough token range."""
    mods = plan["modules"]
    suite = plan["case_suite"]
    doc1_desc = (
        f"Doc 1 14 项核心兼容性套件 ({plan['case_count']} 项，含全部 14 项要求)"
        if suite == "doc1_core"
        else (
            f"Doc 1 核心子集 ({plan['case_count']} 项冒烟)"
            if suite == "smoke"
            else (
                "Doc 1 14 项核心 + 扩展三协议用例 (已包含在全量 115 项中)"
                if suite == "all"
                else "未开启（可用 --tier baseline 或 --tier compat-only 开启）"
            )
        )
    )
    lines = [
        f"解析执行方案: preset={plan['preset']}（{plan['preset_label']}）",
        f"  - [ON ] 三协议连通性探活 (protocols={plan['protocols_arg']})",
        f"  - [{'ON ' if mods['doc1_core_compat'] else 'OFF'}] Doc 1 核心兼容性: {doc1_desc}",
        f"  - [{'ON ' if mods['retest92'] else 'OFF'}] Doc 2 完整 92 项缺陷复测: "
        + ("已开启 (92 项全量)" if mods["retest92"] else "未开启（可用 --with-retest92 或 --all 开启）"),
        f"  - [{'ON ' if mods['ttft_tpot'] else 'OFF'}] Doc 1 TTFT/TPOT 冷请求基线: "
        + (f"mode={plan['ttft_mode']}, samples={plan['ttft_samples']}" if mods["ttft_tpot"] else "已跳过（可用 --with-ttft 开启）"),
        f"  - [{'ON ' if mods['cache_70k'] else 'OFF'}] Doc 1 70k 缓存验证: "
        + (f"Warm → {plan['cache_wait_s']}s → Probe" if mods["cache_70k"] else "已跳过（可用 --with-cache 开启）"),
        f"  - [{'ON ' if mods['stress'] else 'OFF'}] 阶梯并发 SLA 压测: "
        + (f"levels={plan['stress_levels']}, reqs/level={plan['stress_requests']}" if mods["stress"] else "未开启（可用 --with-stress 或 --all 开启）"),
        f"  - [{'ON ' if (mods['yuanji_run'] or mods['yuanji_summary']) else 'OFF'}] yuanji-sla-benchmark 联动: "
        + ("已开启" if (mods["yuanji_run"] or mods["yuanji_summary"]) else "未开启（可用 --yuanji-run / --yuanji-summary 开启）"),
        f"  - 预估 Token 消耗区间: {plan['estimated_tokens_label']}",
    ]
    return "\n".join(lines)


def execute_verify(
    *,
    base_url: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    tier: str = "baseline",
    run_all: bool = False,
    protocols_arg: str = "auto",
    chat_path: str = PROTOCOL_PATHS["chat"],
    responses_path: str = PROTOCOL_PATHS["responses"],
    messages_path: str = PROTOCOL_PATHS["messages"],
    concurrency: int = 4,
    with_retest92: Optional[bool] = None,
    with_stress: Optional[bool] = None,
    with_ttft: Optional[bool] = None,
    with_cache: Optional[bool] = None,
    ttft_mode: Optional[str] = None,
    ttft_samples: Optional[int] = None,
    cache_wait: Optional[float] = None,
    skip_cache: bool = False,
    stress_concurrency: Optional[str] = None,
    stress_requests: int = 8,
    token_scale: float = 1.0,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout_s: float = 180.0,
    verify_ssl: bool = True,
    arxivmath_score: Optional[float] = None,
    yuanji_run: bool = False,
    yuanji_summary: Optional[str] = None,
    yuanji_dir: Optional[str] = None,
    node_label: str = "knl-pc",
    out_dir: Optional[Path] = None,
    generate_pdf: bool = True,
    quiet: bool = False,
) -> Tuple[Dict[str, Any], Path, Dict[str, Any]]:
    """Core verification orchestrator (runs on knl-pc or local selftest)."""
    redactor = Redactor(secrets=[api_key])
    started_at = _utc_now()
    run_id = out_dir.name if out_dir else _new_run_id()
    out_path = out_dir or (Path.cwd() / "runs" / run_id)
    out_path.mkdir(parents=True, exist_ok=True)
    events_file = out_path / "events.jsonl"

    def log_event(ev: Dict[str, Any]) -> None:
        clean = redactor.redact_obj({"ts": _utc_now(), **ev})
        with events_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(clean, ensure_ascii=False) + "\n")
        if not quiet:
            phase = clean.get("phase", "info")
            msg = clean.get("message") or json.dumps({k: v for k, v in clean.items() if k not in ("ts", "phase")}, ensure_ascii=False)
            print(f"[{phase}] {msg}", flush=True)

    plan = resolve_execution_plan(
        tier=tier,
        run_all=run_all,
        protocols_arg=protocols_arg,
        with_retest92=with_retest92,
        with_stress=with_stress,
        with_ttft=with_ttft,
        with_cache=with_cache,
        skip_cache=skip_cache,
        ttft_mode=ttft_mode,
        ttft_samples=ttft_samples,
        cache_wait=cache_wait,
        stress_concurrency=stress_concurrency,
        stress_requests=stress_requests,
        yuanji_run=yuanji_run,
        yuanji_summary=yuanji_summary,
        token_scale=token_scale,
    )
    resolved_tier = plan["preset"]
    resolved_ttft_mode = plan["ttft_mode"]
    resolved_ttft_samples = plan["ttft_samples"]
    resolved_cache_wait = plan["cache_wait_s"]
    run_cache = plan["modules"]["cache_70k"]
    stress_levels = plan["stress_levels"]

    custom_paths = {"chat": chat_path, "responses": responses_path, "messages": messages_path}
    if protocols_arg == "auto":
        req_protocols = ["chat", "responses", "messages"]
    else:
        req_protocols = [p.strip().lower() for p in protocols_arg.split(",") if p.strip()]

    client = HttpClient(
        base_url=base_url,
        api_key=api_key,
        redactor=redactor,
        extra_headers=extra_headers,
        timeout_s=timeout_s,
        verify_ssl=verify_ssl,
    )

    monitor = HostMonitor(interval_s=1.0, node_label=node_label)
    monitor.start()

    try:
        log_event(
            {
                "phase": "init",
                "message": (
                    f"开始 Kimi K3.1 Pro 验证 (preset={resolved_tier}, model={model}, "
                    f"node={node_label}, url={redactor.mask_url(base_url)})"
                ),
            }
        )
        log_event({"phase": "plan", "message": format_execution_plan(plan), "execution_plan": plan})

        # 1. Protocol discovery & connectivity
        protocols = probe_protocols(client, model, req_protocols, custom_paths=custom_paths)
        for pname, pinfo in protocols.items():
            log_event({"phase": "probe", "protocol": pname, "status": pinfo["status"], "http": pinfo.get("http_status"), "reason": pinfo.get("reason")})

        # 2. Build test case list based on resolved execution plan
        doc2_cases = build_doc2_cases()
        ext_cases = build_doc1_extended_cases()
        suite = plan["case_suite"]
        if suite == "none":
            selected_cases: List[CaseSpec] = []
        elif suite == "smoke":
            selected_cases = [c for c in (doc2_cases + ext_cases) if c.case_id in SMOKE_CASE_IDS]
        elif suite == "doc1_core":
            selected_cases = [c for c in (doc2_cases + ext_cases) if c.doc1_core]
        elif suite == "retest92":
            selected_cases = doc2_cases
        else:
            selected_cases = doc2_cases + ext_cases

        # 3. Execute cases concurrently (marking unavailable protocols as skipped cleanly)
        def _exec_one(spec: CaseSpec) -> Dict[str, Any]:
            pinfo = protocols.get(spec.protocol) or {}
            if not pinfo.get("enabled"):
                return {
                    "case_id": spec.case_id,
                    "name": spec.name,
                    "protocol": spec.protocol,
                    "dimension": spec.dimension,
                    "compat_group": spec.compat_group,
                    "level": spec.level,
                    "source": spec.source,
                    "doc1_core": spec.doc1_core,
                    "status": "skipped",
                    "http_status": None,
                    "e2e_ms": None,
                    "ttft_ms": None,
                    "tpot_ms": None,
                    "output_tokens": None,
                    "prompt_tokens": None,
                    "cached_tokens": None,
                    "model_echo": None,
                    "request_ids": [],
                    "diagnosis": f"协议 {spec.protocol} 未开放/未启用（{pinfo.get('status')}），标 N/A 跳过，不以其他协议替代",
                    "meta": {},
                }
            path = custom_paths[spec.protocol]
            try:
                status, diag, resp, meta_extra = spec.runner(client, path, model)
            except Exception as exc:
                status, diag, resp, meta_extra = "failed", f"用例执行内部异常: {redactor.redact_text(str(exc), 200)}", None, {}

            rec = {
                "case_id": spec.case_id,
                "name": spec.name,
                "protocol": spec.protocol,
                "dimension": spec.dimension,
                "compat_group": spec.compat_group,
                "level": spec.level,
                "source": spec.source,
                "doc1_core": spec.doc1_core,
                "status": status,
                "http_status": resp.status if resp else None,
                "e2e_ms": resp.e2e_ms if resp else None,
                "ttft_ms": resp.ttft_ms if resp else None,
                "tpot_ms": resp.tpot_ms if resp else None,
                "output_tokens": resp.output_tokens if resp else None,
                "prompt_tokens": resp.prompt_tokens if resp else None,
                "cached_tokens": resp.cached_tokens if resp else None,
                "model_echo": resp.model_echo if resp else None,
                "request_ids": resp.request_ids if resp else [],
                "usage": redactor.redact_obj(resp.usage) if resp and resp.usage else {},
                "diagnosis": redactor.redact_text(diag, 400),
                "meta": redactor.redact_obj(meta_extra, max_str_len=240),
            }
            if status in ("failed", "blocked") and resp is not None:
                rec["response_excerpt"] = redactor.redact_text(resp.body_text, 400)
            return rec

        case_results_map: Dict[str, Dict[str, Any]] = {}
        if selected_cases:
            log_event({"phase": "cases", "message": f"开始执行 {len(selected_cases)} 项功能与兼容性用例 (suite={suite}, concurrency={concurrency})..."})
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
                fut_map = {ex.submit(_exec_one, spec): spec for spec in selected_cases}
                done_cnt = 0
                for fut in as_completed(fut_map):
                    spec = fut_map[fut]
                    rec = fut.result()
                    case_results_map[spec.case_id] = rec
                    done_cnt += 1
                    if done_cnt % 20 == 0 or rec["status"] in ("failed", "blocked") or done_cnt == len(selected_cases):
                        log_event(
                            {
                                "phase": "cases",
                                "progress": f"{done_cnt}/{len(selected_cases)}",
                                "case_id": rec["case_id"],
                                "status": rec["status"],
                                "http": rec["http_status"],
                                "e2e_ms": rec["e2e_ms"],
                            }
                        )
        else:
            log_event({"phase": "cases", "message": f"当前模式 (preset={resolved_tier}, suite=none) 跳过功能兼容性用例执行"})
        case_results = [case_results_map[s.case_id] for s in selected_cases]

        # 4. TTFT & TPOT cold-request benchmark (only if chat is available and enabled)
        if (protocols.get("chat") or {}).get("enabled") and resolved_ttft_mode != "skip":
            log_event({"phase": "ttft_tpot", "message": f"执行 TTFT/TPOT 冷请求基线测试 (mode={resolved_ttft_mode}, samples={resolved_ttft_samples})..."})
            ttft_tpot_res = run_ttft_tpot_benchmark(
                client,
                chat_path,
                model,
                mode=resolved_ttft_mode,
                samples_per_bucket=resolved_ttft_samples,
                token_scale=token_scale,
                on_event=log_event,
            )
        else:
            ttft_tpot_res = run_ttft_tpot_benchmark(client, chat_path, model, mode="skip")

        # 5. Cache 70k Warm -> 30s -> Probe
        if (protocols.get("chat") or {}).get("enabled") and run_cache:
            log_event({"phase": "cache", "message": f"执行 70k Warm → {resolved_cache_wait}s → Probe 缓存验证..."})
            cache_res = run_cache_ttl_verification(
                client,
                chat_path,
                model,
                wait_seconds=resolved_cache_wait,
                token_scale=token_scale,
                skip=False,
                on_event=log_event,
            )
        else:
            cache_res = {"executed": False, "passed": None, "reason": "本次已跳过缓存验证或 Chat 不可用"}

        # 6. Stepped concurrency SLA stress test
        if (protocols.get("chat") or {}).get("enabled") and stress_levels:
            log_event({"phase": "stress", "message": f"执行阶梯并发 SLA 压测 (levels={stress_levels}, reqs/level={stress_requests})..."})
            stress_res = run_stepped_sla_stress(
                client,
                chat_path,
                model,
                concurrency_levels=stress_levels,
                requests_per_level=stress_requests,
                token_scale=token_scale,
                on_event=log_event,
            )
        else:
            stress_res = {"executed": False, "levels": [], "roofline": {}}

        # 7. Optional yuanji-sla-benchmark execution or merge
        yuanji_res: Dict[str, Any] = {"available": False, "executed": False}
        if yuanji_summary:
            yuanji_res = parse_yuanji_summary(yuanji_summary)
            log_event({"phase": "yuanji", "message": f"已加载外部 yuanji-sla-benchmark 摘要: available={yuanji_res.get('available')}"})
        elif yuanji_run and (protocols.get("chat") or {}).get("enabled"):
            log_event({"phase": "yuanji", "message": "正在调用 yuanji-sla-benchmark 执行联合压测..."})
            yuanji_res = run_yuanji_benchmark(
                base_url=base_url,
                chat_path=chat_path,
                api_key=api_key,
                model=model,
                yuanji_dir=yuanji_dir,
                redactor=redactor,
            )
            log_event({"phase": "yuanji", "available": yuanji_res.get("available"), "reason": yuanji_res.get("reason", "ok")})
    finally:
        host_monitor_summary = monitor.stop()

    finished_at = _utc_now()
    run_data: Dict[str, Any] = {
        "schema_version": "1.1",
        "tool_version": __version__,
        "meta": {
            "run_id": run_id,
            "base_url_masked": redactor.mask_url(base_url),
            "model": model,
            "tier": resolved_tier,
            "raw_tier": tier,
            "execution_plan": plan,
            "node_label": node_label,
            "started_at": started_at,
            "finished_at": finished_at,
            "arxivmath_score": arxivmath_score,
            "paths": custom_paths,
        },
        "protocols": redactor.redact_obj(protocols),
        "ttft_tpot": redactor.redact_obj(ttft_tpot_res),
        "cache": redactor.redact_obj(cache_res),
        "stress": redactor.redact_obj(stress_res),
        "yuanji_benchmark": redactor.redact_obj(yuanji_res),
        "host_monitor": redactor.redact_obj(host_monitor_summary),
        "cases": case_results,
    }
    run_data["evaluation"] = evaluate_run(run_data)

    # Final redaction guard before writing run.json
    run_json_text = json.dumps(run_data, ensure_ascii=False, indent=2)
    leaks = verify_no_secret_leak(run_json_text, [api_key])
    if leaks:
        run_json_text = redactor.redact_text(run_json_text)
        run_data = json.loads(run_json_text)

    (out_path / "run.json").write_text(run_json_text, encoding="utf-8")
    report_info = write_all_reports(run_data, out_path, generate_pdf=generate_pdf)
    log_event({"phase": "done", "verdict": run_data["evaluation"]["overall_verdict"], **report_info})
    return run_data, out_path, report_info


def _build_remote_verify_args(args: argparse.Namespace) -> List[str]:
    """Build the remote `verify` CLI argument list, forwarding all mode & composable switches seamlessly."""
    verify_args = [
        "--base-url", args.base_url,
        "--model", args.model,
        "--tier", args.tier,
        "--protocols", args.protocols,
        "--chat-path", args.chat_path,
        "--responses-path", args.responses_path,
        "--messages-path", args.messages_path,
        "--concurrency", str(args.concurrency),
        "--stress-requests", str(args.stress_requests),
        "--timeout", str(args.timeout),
    ]
    if getattr(args, "run_all", False):
        verify_args += ["--all"]
    if getattr(args, "with_retest92", None) is True:
        verify_args += ["--with-retest92"]
    elif getattr(args, "with_retest92", None) is False:
        verify_args += ["--no-retest92"]
    if getattr(args, "with_stress", None) is True:
        verify_args += ["--with-stress"]
    elif getattr(args, "with_stress", None) is False:
        verify_args += ["--no-stress"]
    if getattr(args, "with_ttft", None) is True:
        verify_args += ["--with-ttft"]
    elif getattr(args, "with_ttft", None) is False:
        verify_args += ["--no-ttft"]
    if getattr(args, "with_cache", None) is True:
        verify_args += ["--with-cache"]
    elif getattr(args, "with_cache", None) is False:
        verify_args += ["--no-cache"]
    if args.ttft_mode:
        verify_args += ["--ttft-mode", args.ttft_mode]
    if args.ttft_samples is not None:
        verify_args += ["--ttft-samples", str(args.ttft_samples)]
    if args.cache_wait is not None:
        verify_args += ["--cache-wait", str(args.cache_wait)]
    if args.stress_concurrency is not None:
        verify_args += ["--stress-concurrency", args.stress_concurrency]
    if args.arxivmath_score is not None:
        verify_args += ["--arxivmath-score", str(args.arxivmath_score)]
    if args.yuanji_run:
        verify_args += ["--yuanji-run"]
    if args.yuanji_summary:
        verify_args += ["--yuanji-summary", args.yuanji_summary]
    if args.insecure:
        verify_args += ["--insecure"]
    if args.no_pdf:
        verify_args += ["--no-pdf"]
    for h in args.header or []:
        verify_args += ["--header", h]
    return verify_args


def _cmd_verify(args: argparse.Namespace) -> int:
    api_key = _read_api_key(args)
    if not api_key:
        print("错误: 必须通过环境变量 KIMI_API_KEY 或 --api-key-stdin 提供 API Key（禁止通过命令行参数明文传入）", file=sys.stderr)
        return 2
    run_data, out_path, rep = execute_verify(
        base_url=args.base_url,
        api_key=api_key,
        model=args.model,
        tier=args.tier,
        run_all=args.run_all,
        protocols_arg=args.protocols,
        chat_path=args.chat_path,
        responses_path=args.responses_path,
        messages_path=args.messages_path,
        concurrency=args.concurrency,
        with_retest92=args.with_retest92,
        with_stress=args.with_stress,
        with_ttft=args.with_ttft,
        with_cache=args.with_cache,
        ttft_mode=args.ttft_mode,
        ttft_samples=args.ttft_samples,
        cache_wait=args.cache_wait,
        stress_concurrency=args.stress_concurrency,
        stress_requests=args.stress_requests,
        token_scale=args.token_scale,
        extra_headers=_parse_headers(args.header),
        timeout_s=args.timeout,
        verify_ssl=not args.insecure,
        arxivmath_score=_load_arxivmath_score(args),
        yuanji_run=args.yuanji_run,
        yuanji_summary=args.yuanji_summary,
        yuanji_dir=args.yuanji_dir,
        node_label=args.node_label,
        out_dir=Path(args.out_dir).expanduser() if args.out_dir else None,
        generate_pdf=not args.no_pdf,
    )
    ev = run_data["evaluation"]
    print(f"\n=== 验收结论: {ev['overall_verdict']} ({ev['overall_label']}) ===")
    print(f"产物目录: {out_path}")
    print(f"报告路径: {rep['report_md']} | {rep['report_html']} | PDF={rep['report_pdf'] or rep['pdf_message']}")
    return 0


def _cmd_remote_run(args: argparse.Namespace) -> int:
    api_key = (os.environ.get("KIMI_API_KEY") or "").strip()
    if not api_key:
        print("错误: 请通过环境变量 KIMI_API_KEY=<KEY> 提供密钥，远端将经 SSH stdin 内存传输至 knl-pc。", file=sys.stderr)
        return 2
    run_id = args.run_id or _new_run_id("knl")
    verify_args = _build_remote_verify_args(args)

    local_out = run_remote_verify(
        host=args.host,
        remote_dir=args.remote_dir,
        api_key=api_key,
        verify_args=verify_args,
        local_runs_root=Path(args.local_runs_dir).expanduser(),
        run_id=run_id,
        sync_first=not args.no_sync,
    )
    print(f"\n[remote] 完成！本地拉回目录: {local_out}")
    for fn in ("report.md", "report.html", "report.pdf", "run.json"):
        p = local_out / fn
        if p.exists():
            print(f"  - {p} ({p.stat().st_size:,} bytes)")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    in_path = Path(args.run_json).expanduser()
    if in_path.is_dir():
        in_path = in_path / "run.json"
    run_data = json.loads(in_path.read_text(encoding="utf-8"))
    if args.yuanji_summary:
        run_data["yuanji_benchmark"] = parse_yuanji_summary(args.yuanji_summary)
    if args.arxivmath_score is not None:
        run_data.setdefault("meta", {})["arxivmath_score"] = float(args.arxivmath_score)
    run_data["evaluation"] = evaluate_run(run_data)
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else in_path.parent
    (out_dir / "run.json").write_text(json.dumps(run_data, ensure_ascii=False, indent=2), encoding="utf-8")
    rep = write_all_reports(run_data, out_dir, generate_pdf=not args.no_pdf)
    print(f"报告重新渲染完成: {rep}")
    return 0


def _cmd_selftest(args: argparse.Namespace) -> int:
    secret_key = "sk-selftest-secret-kimi-9876543210-must-never-leak"
    modes = ["passing", "defect"] if args.mode == "both" else [args.mode]
    tiers = ["baseline", "all"] if args.tier == "both" else (["all"] if args.tier == "full" else [args.tier])
    out_root = Path(args.out_dir).expanduser() if args.out_dir else (Path.cwd() / "runs" / _new_run_id("selftest"))
    all_ok = True

    for t in tiers:
        for m in modes:
            print(f"\n================ SELFTEST: TIER={t.upper()} | MODE={m.upper()} ================", flush=True)
            sub_out = out_root / f"{t}-{m}"
            with MockKimiServer(api_key=secret_key, mode=m) as srv:
                run_data, out_path, rep = execute_verify(
                    base_url=srv.base_url,
                    api_key=secret_key,
                    model=DEFAULT_MODEL,
                    tier=t,
                    protocols_arg="auto",
                    concurrency=6,
                    ttft_samples=2,
                    cache_wait=0.15,
                    stress_concurrency="1,4" if t == "all" else None,
                    stress_requests=4,
                    token_scale=0.05,
                    arxivmath_score=64.5 if m == "passing" else 55.0,
                    node_label=args.node_label,
                    out_dir=sub_out,
                    generate_pdf=not args.no_pdf,
                    quiet=args.quiet,
                )

            # Verify zero secret leaks across ALL generated files
            for fn in ("events.jsonl", "run.json", "report.md", "report.html"):
                fp = out_path / fn
                text = fp.read_text(encoding="utf-8")
                leaks = verify_no_secret_leak(text, [secret_key])
                assert not leaks, f"SECRET LEAK DETECTED in {fp}: {leaks}"

            # Verify STRICT REPORT ORDERING: Part 1 (Vendor Baseline) MUST appear BEFORE Part 2 (Our Data)
            for fn in ("report.md", "report.html"):
                txt = (out_path / fn).read_text(encoding="utf-8")
                p1 = txt.find("第一部分：供应商自测基线标准验收")
                p2 = txt.find("第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据")
                assert p1 != -1 and p2 != -1 and p1 < p2, f"Report ordering violation in {fn}: p1={p1}, p2={p2}"
                if t == "baseline":
                    assert "--all" in txt and "--with-retest92" in txt and "--with-stress" in txt, (
                        f"Missing extended-module flag hints in baseline {fn}"
                    )

            ev = run_data["evaluation"]
            cnt_all = ev["counts_all"]
            cnt_doc2 = ev["counts_doc2"]
            print(
                f"[selftest:{t}:{m}] Verdict={ev['overall_verdict']} | Cases={cnt_all['passed']}/{cnt_all['executed']} "
                f"| Compat14={ev['compat_14_covered']}/14 | Stress={ev['stress_executed']} "
                f"| P0={ev['defect_profile']['defect_counts']['P0']} P1={ev['defect_profile']['defect_counts']['P1']} "
                f"| PDF={rep['pdf_ok']} ({rep['pdf_message']})"
            )

            if t == "baseline":
                if len(run_data["cases"]) != 44 or ev["retest92_executed"] or ev["stress_executed"]:
                    print(f"[selftest:baseline:{m}] FAILED suite isolation check", file=sys.stderr)
                    all_ok = False
                if ev["compat_14_covered"] != 14:
                    print(f"[selftest:baseline:{m}] FAILED compat_14 coverage: {ev['compat_14_covered']}/14", file=sys.stderr)
                    all_ok = False
                if m == "passing" and (ev["overall_verdict"] != "PASS" or cnt_all["failed"] != 0):
                    print(f"[selftest:baseline:passing] FAILED assertion: got {ev['overall_verdict']} & {cnt_all}", file=sys.stderr)
                    all_ok = False
                if m == "defect" and (ev["overall_verdict"] != "FAIL" or ev["defect_profile"]["defect_counts"]["P0"] < 2):
                    print(f"[selftest:baseline:defect] FAILED assertion: got {ev['overall_verdict']} & {ev['defect_profile']['defect_counts']}", file=sys.stderr)
                    all_ok = False
            else:
                if len(run_data["cases"]) != 115 or not ev["retest92_executed"] or not ev["stress_executed"]:
                    print(f"[selftest:all:{m}] FAILED full suite check", file=sys.stderr)
                    all_ok = False
                if m == "passing" and (ev["overall_verdict"] != "PASS" or cnt_doc2["passed"] != 92 or cnt_doc2["failed"] != 0):
                    print(f"[selftest:all:passing] FAILED assertion: expected PASS & 92/92, got {ev['overall_verdict']} & {cnt_doc2}", file=sys.stderr)
                    all_ok = False
                if m == "defect" and (ev["overall_verdict"] != "FAIL" or ev["defect_profile"]["defect_counts"]["P0"] < 2):
                    print(f"[selftest:all:defect] FAILED assertion: expected FAIL & P0>=2, got {ev['overall_verdict']} & {ev['defect_profile']['defect_counts']}", file=sys.stderr)
                    all_ok = False

    print(f"\nSelftest 完成，产物位于: {out_root}")
    return 0 if all_ok else 1


def _add_common_verify_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--base-url", required=True, help="目标 API Base URL（例如 https://api.vendor.com）")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"目标模型名（默认 {DEFAULT_MODEL}）")
    p.add_argument(
        "--tier",
        choices=["baseline", "all", "full", "compat-only", "perf-only", "retest92", "smoke"],
        default="baseline",
        help="验证预设模式（默认 baseline = 仅验证客户文档一基线标准；all/full = 全量验证；compat-only / perf-only / retest92 / smoke）",
    )
    p.add_argument(
        "--all",
        dest="run_all",
        action="store_true",
        default=False,
        help="快捷全量开关：一键验证所有内容（等价于 --tier all：文档一基线 + 92 项完整复测 + 阶梯并发压测）",
    )
    p.add_argument("--protocols", default="auto", help="协议列表: auto 或逗号分隔 chat,responses,messages")
    p.add_argument("--chat-path", default=PROTOCOL_PATHS["chat"], help="Chat 协议路径")
    p.add_argument("--responses-path", default=PROTOCOL_PATHS["responses"], help="Responses 协议路径")
    p.add_argument("--messages-path", default=PROTOCOL_PATHS["messages"], help="Messages 协议路径")
    p.add_argument("--concurrency", type=int, default=4, help="功能用例并发数（默认 4）")

    # Composable module switches (override any preset cleanly)
    g_r92 = p.add_mutually_exclusive_group()
    g_r92.add_argument("--with-retest92", dest="with_retest92", action="store_true", default=None, help="开启 Doc 2 全部 92 项缺陷复测（覆盖当前预设）")
    g_r92.add_argument("--no-retest92", dest="with_retest92", action="store_false", help="关闭 Doc 2 全部 92 项缺陷复测（仅保留 Doc 1 核心用例）")

    g_stress = p.add_mutually_exclusive_group()
    g_stress.add_argument("--with-stress", dest="with_stress", action="store_true", default=None, help="开启阶梯并发 SLA 压测（默认梯度 1,4,8，可配合 --stress-concurrency 自定义）")
    g_stress.add_argument("--no-stress", dest="with_stress", action="store_false", help="关闭阶梯并发 SLA 压测")

    g_ttft = p.add_mutually_exclusive_group()
    g_ttft.add_argument("--with-ttft", dest="with_ttft", action="store_true", default=None, help="开启 TTFT/TPOT 冷请求基线测试")
    g_ttft.add_argument("--no-ttft", dest="with_ttft", action="store_false", help="关闭 TTFT/TPOT 冷请求基线测试")

    g_cache = p.add_mutually_exclusive_group()
    g_cache.add_argument("--with-cache", dest="with_cache", action="store_true", default=None, help="开启 70k Warm→30s→Probe 缓存验证")
    g_cache.add_argument("--no-cache", "--skip-cache", dest="with_cache", action="store_false", help="关闭/跳过 70k 缓存验证")

    p.add_argument("--ttft-mode", choices=["quick", "full", "skip"], default=None, help="TTFT 模式: quick(16k/64k/100k) | full(全部5档) | skip")
    p.add_argument("--ttft-samples", type=int, default=None, help="每档冷请求样本数（默认 10，smoke 默认 2）")
    p.add_argument("--cache-wait", type=float, default=None, help="缓存 Warm→Probe 等待秒数（默认 30）")
    p.add_argument("--stress-concurrency", default=None, help="阶梯并发压测梯度（如 1,4,8,16；指定非空值将自动开启压测）")
    p.add_argument("--stress-requests", type=int, default=8, help="每档并发请求数（默认 8）")
    p.add_argument("--arxivmath-score", type=float, default=None, help="传入外部实测 arxivmath 分数（原厂基线 64.7959）")
    p.add_argument("--arxivmath-json", default=None, help="从外部评测 JSON 读取 arxivmath 分数")
    p.add_argument("--yuanji-run", action="store_true", help="联合调用 knl-pc 上的 yuanji-sla-benchmark 压测")
    p.add_argument("--yuanji-summary", default=None, help="合并已有 yuanji-sla-benchmark 的 perf_summary.json 或目录")
    p.add_argument("--header", action="append", default=[], help="附加自定义非鉴权请求头，格式 'Key: Value'")
    p.add_argument("--timeout", type=float, default=180.0, help="单请求超时秒数（默认 180）")
    p.add_argument("--insecure", action="store_true", help="跳过 TLS 证书校验（仅测试自签网关）")
    p.add_argument("--no-pdf", action="store_true", help="仅生成 Markdown 与 HTML，不调用 Chrome 渲染 PDF")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kimi_check.py",
        description="Kimi K3.1 Pro API 供应商自测基线验收、92+ 项缺陷复测与 SLA 压测工具（默认仅验证客户文档一基线标准，支持 --all 全量与组合开关）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # remote-run (PRIMARY RECOMMENDED ENTRYPOINT -> executes on knl-pc!)
    p_rem = sub.add_parser("remote-run", help="同步至 knl-pc 远端执行验证/压测/监控并拉回全套报告（默认 baseline 仅验证文档一基线）")
    _add_common_verify_args(p_rem)
    p_rem.add_argument("--host", default="knl-pc", help="SSH 远端压测主机（默认 knl-pc）")
    p_rem.add_argument("--remote-dir", default="~/work/kimi-api-check", help="远端仓库路径（默认 ~/work/kimi-api-check）")
    p_rem.add_argument("--local-runs-dir", default="./runs", help="本地拉回报告根目录（默认 ./runs）")
    p_rem.add_argument("--run-id", default=None, help="自定义 Run ID")
    p_rem.add_argument("--no-sync", action="store_true", help="跳过同步步骤直接执行远端已有代码")
    p_rem.set_defaults(func=_cmd_remote_run)

    # verify (local execution — run directly on the current host, or invoked by remote-run)
    p_ver = sub.add_parser("verify", help="在当前主机直接执行验证、监控与报告生成（默认 baseline 仅验证文档一基线）")
    _add_common_verify_args(p_ver)
    p_ver.add_argument("--api-key-stdin", action="store_true", help="从 stdin 第一行读取 KIMI_API_KEY（避免出现在进程参数中）")
    p_ver.add_argument("--token-scale", type=float, default=1.0, help="Prompt 长度缩放比例（仅测试/调试用，默认 1.0）")
    p_ver.add_argument("--yuanji-dir", default=None, help="指定 yuanji-sla-benchmark 仓库目录")
    p_ver.add_argument("--node-label", default="local", help="报告中展示的执行节点名（默认 local）")
    p_ver.add_argument("--out-dir", default=None, help="输出目录（默认 ./runs/<run_id>）")
    p_ver.set_defaults(func=_cmd_verify)

    # report (re-render reports from run.json + optional yuanji merge)
    p_rep = sub.add_parser("report", help="基于已有 run.json 重新渲染 report.md/html/pdf（支持融合 yuanji 压测数据）")
    p_rep.add_argument("run_json", help="run.json 文件路径或包含它的目录")
    p_rep.add_argument("--yuanji-summary", default=None, help="附加融合的 yuanji-sla-benchmark perf_summary.json 或目录")
    p_rep.add_argument("--arxivmath-score", type=float, default=None, help="补充注入 arxivmath 实测分数")
    p_rep.add_argument("--out-dir", default=None, help="输出目录（默认与 run.json 同目录）")
    p_rep.add_argument("--no-pdf", action="store_true", help="跳过 PDF 渲染")
    p_rep.set_defaults(func=_cmd_report)

    # selftest
    p_st = sub.add_parser("selftest", help="启动内置 Mock Kimi K3.1 Pro 服务端执行端到端自测（默认覆盖 baseline 与 all 双档、passing 与 defect 双模式）")
    p_st.add_argument("--mode", choices=["passing", "defect", "both"], default="both", help="Mock 服务端模式（默认 both）")
    p_st.add_argument("--tier", choices=["both", "baseline", "all", "full"], default="both", help="验证档位（默认 both = 同时测 baseline 默认档与 all 全量档）")
    p_st.add_argument("--out-dir", default=None, help="自测输出目录")
    p_st.add_argument("--node-label", default="knl-pc", help="节点标签")
    p_st.add_argument("--no-pdf", action="store_true", help="跳过 PDF 渲染")
    p_st.add_argument("--quiet", action="store_true", help="静默逐条进度日志")
    p_st.set_defaults(func=_cmd_selftest)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
