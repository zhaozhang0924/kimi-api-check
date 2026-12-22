"""Unified CLI for kimi-api-check — 1-to-1 aligned with 《Kimi-K3.1-Pro 供应商自测基线标准》."""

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
from .perf_cache import run_cache_ttl_verification, run_ttft_tpot_benchmark
from .redaction import Redactor, verify_no_secret_leak
from .report import write_all_reports
from .yuanji_bridge import parse_arxivmath_eval, run_yuanji_arxivmath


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
        return sys.stdin.readline().strip()
    return (os.environ.get("KIMI_API_KEY") or "").strip()


def _fmt_token_range(lo: int, hi: int) -> str:
    if hi >= 1_000_000:
        return f"~{lo / 1_000_000:.2f}M - {hi / 1_000_000:.2f}M tokens"
    if hi >= 1_000:
        return f"~{max(1, round(lo / 1_000))}k - {max(1, round(hi / 1_000))}k tokens"
    return f"~{lo} - {hi} tokens"


def build_baseline_cases() -> List[CaseSpec]:
    """Return the curated 53-case suite strictly covering PDF Section 2 (#1 ~ #14)."""
    doc2_core = [c for c in build_doc2_cases() if c.doc1_core]
    ext_core = build_doc1_extended_cases()
    return doc2_core + ext_core


def resolve_execution_plan(
    *,
    tier: str = "baseline",
    protocols_arg: str = "auto",
    with_ttft: Optional[bool] = None,
    with_cache: Optional[bool] = None,
    skip_cache: bool = False,
    ttft_mode: Optional[str] = None,
    ttft_samples: Optional[int] = None,
    cache_wait: Optional[float] = None,
    run_arxivmath: bool = False,
    arxivmath_eval_dir: Optional[str] = None,
    token_scale: float = 1.0,
) -> Dict[str, Any]:
    """Resolve preset (--tier) + composable switches into a concrete execution plan."""
    preset_defaults: Dict[str, Dict[str, Any]] = {
        "baseline": {"case_suite": "baseline", "ttft_mode": "quick", "ttft_samples": 10, "cache": True},
        "full-ttft": {"case_suite": "baseline", "ttft_mode": "full", "ttft_samples": 10, "cache": True},
        "compat-only": {"case_suite": "baseline", "ttft_mode": "skip", "ttft_samples": 0, "cache": False},
        "perf-only": {"case_suite": "none", "ttft_mode": "quick", "ttft_samples": 10, "cache": True},
        "smoke": {"case_suite": "smoke", "ttft_mode": "quick", "ttft_samples": 2, "cache": False},
    }
    if tier not in preset_defaults:
        raise ValueError(f"Unsupported tier: {tier}")
    base = preset_defaults[tier]
    case_suite = str(base["case_suite"])
    baseline_count = len(build_baseline_cases())
    suite_counts = {"baseline": baseline_count, "smoke": len(SMOKE_CASE_IDS), "none": 0}
    case_count = suite_counts[case_suite]

    if with_ttft is False:
        resolved_ttft_mode = "skip"
    elif with_ttft is True:
        resolved_ttft_mode = ttft_mode if ttft_mode in ("quick", "full") else (base["ttft_mode"] if base["ttft_mode"] != "skip" else "quick")
    elif ttft_mode is not None:
        resolved_ttft_mode = ttft_mode
    else:
        resolved_ttft_mode = str(base["ttft_mode"])

    ttft_on = resolved_ttft_mode != "skip"
    resolved_ttft_samples = 0 if not ttft_on else int(ttft_samples if ttft_samples is not None else (base["ttft_samples"] or 10))

    if skip_cache or with_cache is False:
        cache_on = False
    elif with_cache is True:
        cache_on = True
    else:
        cache_on = bool(base["cache"])
    resolved_cache_wait = float(cache_wait) if cache_wait is not None else 30.0

    est_lo, est_hi = 200, 400
    case_tok_map = {"baseline": (20_000, 35_000), "smoke": (6_000, 10_000), "none": (0, 0)}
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

    mode_meta = VALIDATION_MODES.get(tier, {"label": tier, "summary": ""})
    return {
        "preset": tier,
        "preset_label": mode_meta["label"],
        "protocols_arg": protocols_arg,
        "case_suite": case_suite,
        "case_count": case_count,
        "ttft_mode": resolved_ttft_mode,
        "ttft_samples": resolved_ttft_samples,
        "cache_wait_s": resolved_cache_wait,
        "modules": {
            "arxivmath": bool(run_arxivmath or arxivmath_eval_dir),
            "protocol_probe": True,
            "compat_14": case_suite != "none",
            "ttft_tpot": ttft_on,
            "cache_70k": cache_on,
        },
        "estimated_tokens_min": est_lo,
        "estimated_tokens_max": est_hi,
        "estimated_tokens_label": _fmt_token_range(est_lo, est_hi),
    }


def format_execution_plan(plan: Dict[str, Any]) -> str:
    mods = plan["modules"]
    lines = [
        f"执行方案: tier={plan['preset']}（{plan['preset_label']}）",
        f"  - 一、效果要求 (arxivmath): {'ON' if mods['arxivmath'] else '外部传入/未开启'}",
        f"  - 二、功能兼容性 (#1~#14): {'ON (' + str(plan['case_count']) + ' 用例)' if mods['compat_14'] else 'OFF'} (protocols={plan['protocols_arg']})",
        f"  - 三/四、TTFT & TPOT 冷请求: {'ON (mode=' + plan['ttft_mode'] + ', samples=' + str(plan['ttft_samples']) + ')' if mods['ttft_tpot'] else 'OFF'}",
        f"  - 五、70k 缓存基线: {'ON (Warm → ' + str(plan['cache_wait_s']) + 's → Probe)' if mods['cache_70k'] else 'OFF'}",
        f"  - 预估接口自测 Token（不含 arxivmath）: {plan['estimated_tokens_label']}",
    ]
    return "\n".join(lines)


def execute_verify(
    *,
    base_url: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    tier: str = "baseline",
    protocols_arg: str = "auto",
    chat_path: str = PROTOCOL_PATHS["chat"],
    responses_path: str = PROTOCOL_PATHS["responses"],
    messages_path: str = PROTOCOL_PATHS["messages"],
    concurrency: int = 4,
    with_ttft: Optional[bool] = None,
    with_cache: Optional[bool] = None,
    ttft_mode: Optional[str] = None,
    ttft_samples: Optional[int] = None,
    cache_wait: Optional[float] = None,
    skip_cache: bool = False,
    token_scale: float = 1.0,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout_s: float = 180.0,
    verify_ssl: bool = True,
    run_arxivmath: bool = False,
    arxivmath_eval_dir: Optional[str] = None,
    arxivmath_score: Optional[float] = None,
    arxivmath_limit: Optional[int] = None,
    arxivmath_repeats: int = 1,
    arxivmath_batch_size: int = 15,
    yuanji_dir: Optional[str] = None,
    node_label: str = "local",
    out_dir: Optional[Path] = None,
    generate_pdf: bool = True,
    quiet: bool = False,
) -> Tuple[Dict[str, Any], Path, Dict[str, Any]]:
    """Core verification orchestrator strictly aligned with the PDF baseline standard."""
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
        protocols_arg=protocols_arg,
        with_ttft=with_ttft,
        with_cache=with_cache,
        skip_cache=skip_cache,
        ttft_mode=ttft_mode,
        ttft_samples=ttft_samples,
        cache_wait=cache_wait,
        run_arxivmath=run_arxivmath,
        arxivmath_eval_dir=arxivmath_eval_dir,
        token_scale=token_scale,
    )
    resolved_ttft_mode = plan["ttft_mode"]
    resolved_ttft_samples = plan["ttft_samples"]
    resolved_cache_wait = plan["cache_wait_s"]
    run_cache = plan["modules"]["cache_70k"]

    custom_paths = {"chat": chat_path, "responses": responses_path, "messages": messages_path}
    req_protocols = ["chat", "responses", "messages"] if protocols_arg == "auto" else [p.strip().lower() for p in protocols_arg.split(",") if p.strip()]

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
                "message": f"开始 Kimi-K3.1-Pro 基线自测 (tier={tier}, model={model}, url={redactor.mask_url(base_url)})",
            }
        )
        log_event({"phase": "plan", "message": format_execution_plan(plan), "execution_plan": plan})

        # Step 1: Section 一 — arxivmath evaluation (if requested or provided via eval dir)
        arxivmath_eval: Dict[str, Any] = {}
        if arxivmath_eval_dir:
            arxivmath_eval = parse_arxivmath_eval(arxivmath_eval_dir)
            if arxivmath_score is None and isinstance(arxivmath_eval.get("score"), (int, float)):
                arxivmath_score = float(arxivmath_eval["score"])
            log_event({"phase": "arxivmath", "message": f"已加载 yuanji-bench arxivmath 评测目录: available={arxivmath_eval.get('available')}, score={arxivmath_score}"})
        elif run_arxivmath:
            log_event({"phase": "arxivmath", "message": f"调用 yuanji-bench 评测 arxivmath (limit={arxivmath_limit or 'all'}, repeats={arxivmath_repeats}, batch={arxivmath_batch_size})..."})
            arxivmath_eval = run_yuanji_arxivmath(
                base_url=base_url,
                chat_path=chat_path,
                api_key=api_key,
                model=model,
                yuanji_dir=yuanji_dir,
                limit=arxivmath_limit,
                repeats=arxivmath_repeats,
                eval_batch_size=arxivmath_batch_size,
                redactor=redactor,
            )
            if arxivmath_score is None and isinstance(arxivmath_eval.get("score"), (int, float)):
                arxivmath_score = float(arxivmath_eval["score"])
            log_event({"phase": "arxivmath", "available": arxivmath_eval.get("available"), "score": arxivmath_score, "error": arxivmath_eval.get("error")})

        # Step 2: Protocol discovery & connectivity (Chat / Responses / Messages)
        protocols = probe_protocols(client, model, req_protocols, custom_paths=custom_paths)
        for pname, pinfo in protocols.items():
            log_event({"phase": "probe", "protocol": pname, "status": pinfo["status"], "http": pinfo.get("http_status"), "reason": pinfo.get("reason")})

        # Step 3: Section 二 — 14 compatibility items (53 curated cases or smoke subset)
        all_baseline = build_baseline_cases()
        suite = plan["case_suite"]
        if suite == "none":
            selected_cases: List[CaseSpec] = []
        elif suite == "smoke":
            selected_cases = [c for c in all_baseline if c.case_id in SMOKE_CASE_IDS]
        else:
            selected_cases = all_baseline

        def _exec_one(spec: CaseSpec) -> Dict[str, Any]:
            pinfo = protocols.get(spec.protocol) or {}
            if not pinfo.get("enabled"):
                return {
                    "case_id": spec.case_id,
                    "name": spec.name,
                    "protocol": spec.protocol,
                    "compat_group": spec.compat_group,
                    "level": spec.level,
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
                status, diag, resp, meta_extra = "failed", f"用例执行异常: {redactor.redact_text(str(exc), 200)}", None, {}

            rec = {
                "case_id": spec.case_id,
                "name": spec.name,
                "protocol": spec.protocol,
                "compat_group": spec.compat_group,
                "level": spec.level,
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
            log_event({"phase": "cases", "message": f"开始执行 {len(selected_cases)} 项功能兼容性用例（覆盖 #1~#14，concurrency={concurrency}）..."})
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
                fut_map = {ex.submit(_exec_one, spec): spec for spec in selected_cases}
                done_cnt = 0
                for fut in as_completed(fut_map):
                    spec = fut_map[fut]
                    rec = fut.result()
                    case_results_map[spec.case_id] = rec
                    done_cnt += 1
                    if done_cnt % 10 == 0 or rec["status"] in ("failed", "blocked") or done_cnt == len(selected_cases):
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
        case_results = [case_results_map[s.case_id] for s in selected_cases]

        # Step 4: Sections 三 & 四 — Cold TTFT & TPOT benchmark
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

        # Step 5: Section 五 — Cache 70k Warm -> 30s -> Probe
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
    finally:
        host_monitor_summary = monitor.stop()

    finished_at = _utc_now()
    run_data: Dict[str, Any] = {
        "schema_version": "2.0",
        "tool_version": __version__,
        "meta": {
            "run_id": run_id,
            "base_url_masked": redactor.mask_url(base_url),
            "model": model,
            "tier": tier,
            "execution_plan": plan,
            "node_label": node_label,
            "started_at": started_at,
            "finished_at": finished_at,
            "arxivmath_score": arxivmath_score,
            "paths": custom_paths,
        },
        "arxivmath_eval": redactor.redact_obj(arxivmath_eval),
        "protocols": redactor.redact_obj(protocols),
        "ttft_tpot": redactor.redact_obj(ttft_tpot_res),
        "cache": redactor.redact_obj(cache_res),
        "host_monitor": redactor.redact_obj(host_monitor_summary),
        "cases": case_results,
    }
    run_data["evaluation"] = evaluate_run(run_data)

    run_json_text = json.dumps(run_data, ensure_ascii=False, indent=2)
    leaks = verify_no_secret_leak(run_json_text, [api_key])
    if leaks:
        run_json_text = redactor.redact_text(run_json_text)
        run_data = json.loads(run_json_text)

    (out_path / "run.json").write_text(run_json_text, encoding="utf-8")
    report_info = write_all_reports(run_data, out_path, generate_pdf=generate_pdf)
    log_event({"phase": "done", "verdict": run_data["evaluation"]["overall_verdict"], **report_info})
    return run_data, out_path, report_info


def _load_arxivmath_score(args: argparse.Namespace) -> Optional[float]:
    if getattr(args, "arxivmath_score", None) is not None:
        return float(args.arxivmath_score)
    jpath = getattr(args, "arxivmath_json", None)
    if jpath:
        parsed = parse_arxivmath_eval(jpath)
        if parsed.get("available") and isinstance(parsed.get("score"), (int, float)):
            return float(parsed["score"])
    return None


def _cmd_verify(args: argparse.Namespace) -> int:
    api_key = _read_api_key(args)
    if not api_key:
        print("错误: 必须通过环境变量 KIMI_API_KEY 或 --api-key-stdin 提供 API Key（禁止通过命令行明文传入）", file=sys.stderr)
        return 2
    run_data, out_path, rep = execute_verify(
        base_url=args.base_url,
        api_key=api_key,
        model=args.model,
        tier=args.tier,
        protocols_arg=args.protocols,
        chat_path=args.chat_path,
        responses_path=args.responses_path,
        messages_path=args.messages_path,
        concurrency=args.concurrency,
        with_ttft=args.with_ttft,
        with_cache=args.with_cache,
        ttft_mode=args.ttft_mode,
        ttft_samples=args.ttft_samples,
        cache_wait=args.cache_wait,
        token_scale=args.token_scale,
        extra_headers=_parse_headers(args.header),
        timeout_s=args.timeout,
        verify_ssl=not args.insecure,
        run_arxivmath=args.run_arxivmath,
        arxivmath_eval_dir=args.arxivmath_eval_dir or args.arxivmath_json,
        arxivmath_score=_load_arxivmath_score(args),
        arxivmath_limit=args.arxivmath_limit,
        arxivmath_repeats=args.arxivmath_repeats,
        arxivmath_batch_size=args.arxivmath_batch_size,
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


def _cmd_report(args: argparse.Namespace) -> int:
    in_path = Path(args.run_json).expanduser()
    if in_path.is_dir():
        in_path = in_path / "run.json"
    run_data = json.loads(in_path.read_text(encoding="utf-8"))
    if args.arxivmath_eval_dir:
        parsed = parse_arxivmath_eval(args.arxivmath_eval_dir)
        run_data["arxivmath_eval"] = parsed
        if parsed.get("available") and isinstance(parsed.get("score"), (int, float)):
            run_data.setdefault("meta", {})["arxivmath_score"] = float(parsed["score"])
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
    out_root = Path(args.out_dir).expanduser() if args.out_dir else (Path.cwd() / "runs" / _new_run_id("selftest"))
    all_ok = True

    for m in modes:
        print(f"\n================ SELFTEST: MODE={m.upper()} ================", flush=True)
        sub_out = out_root / f"baseline-{m}"
        with MockKimiServer(api_key=secret_key, mode=m) as srv:
            run_data, out_path, rep = execute_verify(
                base_url=srv.base_url,
                api_key=secret_key,
                model=DEFAULT_MODEL,
                tier="baseline",
                protocols_arg="auto",
                concurrency=6,
                ttft_samples=2,
                cache_wait=0.15,
                token_scale=0.05,
                arxivmath_score=64.5 if m == "passing" else 55.0,
                node_label=args.node_label,
                out_dir=sub_out,
                generate_pdf=not args.no_pdf,
                quiet=args.quiet,
            )

        for fn in ("events.jsonl", "run.json", "report.md", "report.html"):
            fp = out_path / fn
            leaks = verify_no_secret_leak(fp.read_text(encoding="utf-8"), [secret_key])
            assert not leaks, f"SECRET LEAK DETECTED in {fp}: {leaks}"

        # Verify 1-to-1 PDF chapter ordering (一 ~ 七) and absence of extraneous Doc 2 Part 2 clutter
        for fn in ("report.md", "report.html"):
            txt = (out_path / fn).read_text(encoding="utf-8")
            positions = [
                txt.find("一、效果要求"),
                txt.find("二、功能兼容性要求"),
                txt.find("三、TTFT 基线"),
                txt.find("四、TPOT 基线"),
                txt.find("五、缓存基线"),
                txt.find("六、自测 Checklist"),
                txt.find("七、逐项检查详情"),
            ]
            assert all(p != -1 for p in positions) and positions == sorted(positions), f"1-to-1 chapter order broken in {fn}: {positions}"
            assert "第二部分：我方深度能力" not in txt, f"Extraneous Part 2 found in {fn}"

        ev = run_data["evaluation"]
        cnt = ev["counts"]
        print(
            f"[selftest:{m}] Verdict={ev['overall_verdict']} | Cases={cnt['passed']}/{cnt['executed']} "
            f"| Compat14={ev['compat_14_covered']}/14 | PDF={rep['pdf_ok']} ({rep['pdf_message']})"
        )
        if ev["compat_14_covered"] != 14:
            all_ok = False
        if m == "passing" and (ev["overall_verdict"] != "PASS" or cnt["failed"] != 0):
            all_ok = False
        if m == "defect" and ev["overall_verdict"] != "FAIL":
            all_ok = False

    print(f"\nSelftest 完成，产物位于: {out_root}")
    return 0 if all_ok else 1


def _add_verify_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--base-url", required=True, help="目标 API Base URL（例如 https://opus.njsrd.com）")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"目标模型名（默认 {DEFAULT_MODEL}）")
    p.add_argument(
        "--tier",
        choices=["baseline", "full-ttft", "compat-only", "perf-only", "smoke"],
        default="baseline",
        help="自测档位：baseline（默认，严格对应客户自测基线标准全部六章）| full-ttft（TTFT 全 5 档）| compat-only | perf-only | smoke",
    )
    p.add_argument("--protocols", default="auto", help="协议列表: auto 或逗号分隔 chat,responses,messages")
    p.add_argument("--chat-path", default=PROTOCOL_PATHS["chat"], help="Chat 协议路径")
    p.add_argument("--responses-path", default=PROTOCOL_PATHS["responses"], help="Responses 协议路径")
    p.add_argument("--messages-path", default=PROTOCOL_PATHS["messages"], help="Messages 协议路径")
    p.add_argument("--concurrency", type=int, default=4, help="功能用例并发数（默认 4）")

    g_ttft = p.add_mutually_exclusive_group()
    g_ttft.add_argument("--with-ttft", dest="with_ttft", action="store_true", default=None, help="开启 TTFT/TPOT 冷请求基线测试")
    g_ttft.add_argument("--no-ttft", dest="with_ttft", action="store_false", help="关闭 TTFT/TPOT 测试")

    g_cache = p.add_mutually_exclusive_group()
    g_cache.add_argument("--with-cache", dest="with_cache", action="store_true", default=None, help="开启 70k Warm→30s→Probe 缓存验证")
    g_cache.add_argument("--no-cache", "--skip-cache", dest="with_cache", action="store_false", help="关闭缓存验证")

    p.add_argument("--ttft-mode", choices=["quick", "full", "skip"], default=None, help="TTFT 模式: quick(16k/64k/100k) | full(全部5档) | skip")
    p.add_argument("--ttft-samples", type=int, default=None, help="每档冷请求样本数（默认 10，smoke 默认 2）")
    p.add_argument("--cache-wait", type=float, default=None, help="缓存 Warm→Probe 等待秒数（默认 30）")

    # Section 一: arxivmath evaluation integration via yuanji-bench
    p.add_argument("--run-arxivmath", action="store_true", help="自动调用本机 yuanji-bench eval bench arxivmath 执行效果评测并并入报告")
    p.add_argument("--arxivmath-eval-dir", default=None, help="读取已完成的 yuanji-bench arxivmath 评测结果目录或 eval_summary.json")
    p.add_argument("--arxivmath-score", type=float, default=None, help="手动传入 arxivmath 实测分数（原厂基线 64.7959）")
    p.add_argument("--arxivmath-json", default=None, help="同 --arxivmath-eval-dir（兼容参数）")
    p.add_argument("--arxivmath-limit", type=int, default=None, help="arxivmath 抽样题数（不传则跑全量 103 题）")
    p.add_argument("--arxivmath-repeats", type=int, default=1, help="arxivmath 重复轮数（默认 1）")
    p.add_argument("--arxivmath-batch-size", type=int, default=15, help="arxivmath 并发批大小（默认 15）")
    p.add_argument("--yuanji-dir", default=None, help="指定 yuanji-sla-benchmark 仓库目录")

    p.add_argument("--header", action="append", default=[], help="附加自定义非鉴权请求头，格式 'Key: Value'")
    p.add_argument("--timeout", type=float, default=180.0, help="单请求超时秒数（默认 180）")
    p.add_argument("--insecure", action="store_true", help="跳过 TLS 证书校验")
    p.add_argument("--no-pdf", action="store_true", help="仅生成 Markdown 与 HTML，不渲染 PDF")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kimi_check.py",
        description="Kimi-K3.1-Pro 供应商自测基线标准 1:1 自动化验收工具（支持联动 yuanji-bench 评测 arxivmath）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ver = sub.add_parser("verify", help="执行《Kimi-K3.1-Pro 供应商自测基线标准》全部验证并产出 1:1 报告")
    _add_verify_args(p_ver)
    p_ver.add_argument("--api-key-stdin", action="store_true", help="从 stdin 第一行读取 KIMI_API_KEY")
    p_ver.add_argument("--token-scale", type=float, default=1.0, help="Prompt 长度缩放比例（仅自测/调试用，默认 1.0）")
    p_ver.add_argument("--node-label", default="local", help="报告中展示的执行节点名")
    p_ver.add_argument("--out-dir", default=None, help="输出目录（默认 ./runs/<run_id>）")
    p_ver.set_defaults(func=_cmd_verify)

    p_rep = sub.add_parser("report", help="基于已有 run.json 重新渲染 report.md/html/pdf（支持补充合并 arxivmath 评测目录）")
    p_rep.add_argument("run_json", help="run.json 文件路径或包含它的目录")
    p_rep.add_argument("--arxivmath-eval-dir", default=None, help="合并 yuanji-bench eval bench arxivmath 评测目录或 eval_summary.json")
    p_rep.add_argument("--arxivmath-score", type=float, default=None, help="补充注入 arxivmath 实测分数")
    p_rep.add_argument("--out-dir", default=None, help="输出目录（默认与 run.json 同目录）")
    p_rep.add_argument("--no-pdf", action="store_true", help="跳过 PDF 渲染")
    p_rep.set_defaults(func=_cmd_report)

    p_st = sub.add_parser("selftest", help="启动内置 Mock Kimi K3.1 Pro 服务端执行端到端自测（passing / defect）")
    p_st.add_argument("--mode", choices=["passing", "defect", "both"], default="both", help="Mock 服务端模式")
    p_st.add_argument("--out-dir", default=None, help="自测输出目录")
    p_st.add_argument("--node-label", default="local", help="节点标签")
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
