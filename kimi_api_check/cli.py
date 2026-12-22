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
from .baselines import DEFAULT_MODEL, PROTOCOL_PATHS
from .cases_doc2 import CaseSpec, build_doc2_cases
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


def execute_verify(
    *,
    base_url: str,
    api_key: str,
    model: str = DEFAULT_MODEL,
    tier: str = "full",
    protocols_arg: str = "auto",
    chat_path: str = PROTOCOL_PATHS["chat"],
    responses_path: str = PROTOCOL_PATHS["responses"],
    messages_path: str = PROTOCOL_PATHS["messages"],
    concurrency: int = 4,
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

    # Defaults by tier
    if ttft_mode is None:
        ttft_mode = {"smoke": "quick", "baseline": "quick", "full": "quick", "retest92": "skip"}.get(tier, "quick")
    if ttft_samples is None:
        ttft_samples = 2 if tier == "smoke" else 10
    if cache_wait is None:
        cache_wait = 30.0
    if tier in ("smoke", "retest92"):
        skip_cache = True
    if stress_concurrency is None:
        stress_levels = [1, 4, 8] if tier == "full" else []
    else:
        stress_levels = [int(x.strip()) for x in stress_concurrency.split(",") if x.strip()]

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
        log_event({"phase": "init", "message": f"开始 Kimi K3.1 Pro 验证 (tier={tier}, model={model}, node={node_label}, url={redactor.mask_url(base_url)})"})

        # 1. Protocol discovery & connectivity
        protocols = probe_protocols(client, model, req_protocols, custom_paths=custom_paths)
        for pname, pinfo in protocols.items():
            log_event({"phase": "probe", "protocol": pname, "status": pinfo["status"], "http": pinfo.get("http_status"), "reason": pinfo.get("reason")})

        # 2. Build test case list based on tier
        doc2_cases = build_doc2_cases()
        ext_cases = build_doc1_extended_cases()
        if tier == "smoke":
            smoke_ids = {"D2-15", "D2-16", "D2-17", "D2-18", "D2-19", "D2-23", "D2-24", "D2-46", "D2-59", "D2-69", "D2-74", "D2-77", "D2-85", "EXT-C01", "EXT-C05", "EXT-C06", "EXT-C09", "EXT-R01", "EXT-M01"}
            selected_cases = [c for c in (doc2_cases + ext_cases) if c.case_id in smoke_ids]
        elif tier == "retest92":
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
        log_event({"phase": "cases", "message": f"开始执行 {len(selected_cases)} 项功能与缺陷用例 (concurrency={concurrency})..."})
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
        case_results = [case_results_map[s.case_id] for s in selected_cases]

        # 4. TTFT & TPOT cold-request benchmark (only if chat is available)
        if (protocols.get("chat") or {}).get("enabled"):
            log_event({"phase": "ttft_tpot", "message": f"执行 TTFT/TPOT 冷请求基线测试 (mode={ttft_mode}, samples={ttft_samples})..."})
            ttft_tpot_res = run_ttft_tpot_benchmark(
                client,
                chat_path,
                model,
                mode=ttft_mode,
                samples_per_bucket=ttft_samples,
                token_scale=token_scale,
                on_event=log_event,
            )
        else:
            ttft_tpot_res = run_ttft_tpot_benchmark(client, chat_path, model, mode="skip")

        # 5. Cache 70k Warm -> 30s -> Probe
        if (protocols.get("chat") or {}).get("enabled") and not skip_cache:
            log_event({"phase": "cache", "message": f"执行 70k Warm → {cache_wait}s → Probe 缓存验证..."})
            cache_res = run_cache_ttl_verification(
                client,
                chat_path,
                model,
                wait_seconds=cache_wait,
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
        "schema_version": "1.0",
        "tool_version": __version__,
        "meta": {
            "run_id": run_id,
            "base_url_masked": redactor.mask_url(base_url),
            "model": model,
            "tier": tier,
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
        protocols_arg=args.protocols,
        chat_path=args.chat_path,
        responses_path=args.responses_path,
        messages_path=args.messages_path,
        concurrency=args.concurrency,
        ttft_mode=args.ttft_mode,
        ttft_samples=args.ttft_samples,
        cache_wait=args.cache_wait,
        skip_cache=args.skip_cache,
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
    if args.ttft_mode:
        verify_args += ["--ttft-mode", args.ttft_mode]
    if args.ttft_samples is not None:
        verify_args += ["--ttft-samples", str(args.ttft_samples)]
    if args.cache_wait is not None:
        verify_args += ["--cache-wait", str(args.cache_wait)]
    if args.skip_cache:
        verify_args += ["--skip-cache"]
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
    out_root = Path(args.out_dir).expanduser() if args.out_dir else (Path.cwd() / "runs" / _new_run_id("selftest"))
    all_ok = True

    for m in modes:
        print(f"\n================ SELFTEST MODE: {m.upper()} ================", flush=True)
        sub_out = out_root / m
        with MockKimiServer(api_key=secret_key, mode=m) as srv:
            run_data, out_path, rep = execute_verify(
                base_url=srv.base_url,
                api_key=secret_key,
                model=DEFAULT_MODEL,
                tier="full",
                protocols_arg="auto",
                concurrency=6,
                ttft_mode="quick",
                ttft_samples=3,
                cache_wait=0.2,
                skip_cache=False,
                stress_concurrency="1,4",
                stress_requests=6,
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

        ev = run_data["evaluation"]
        cnt_doc2 = ev["counts_doc2"]
        print(f"[selftest:{m}] Verdict={ev['overall_verdict']} | Doc2={cnt_doc2['passed']}/{cnt_doc2['executed']} | P0={ev['defect_profile']['defect_counts']['P0']} P1={ev['defect_profile']['defect_counts']['P1']} | PDF={rep['pdf_ok']} ({rep['pdf_message']})")

        if m == "passing":
            if ev["overall_verdict"] != "PASS" or cnt_doc2["passed"] != 92 or cnt_doc2["failed"] != 0:
                print(f"[selftest:passing] FAILED assertion: expected PASS & 92/92, got {ev['overall_verdict']} & {cnt_doc2}", file=sys.stderr)
                all_ok = False
        elif m == "defect":
            if ev["overall_verdict"] != "FAIL" or ev["defect_profile"]["defect_counts"]["P0"] < 2:
                print(f"[selftest:defect] FAILED assertion: expected FAIL & P0>=2, got {ev['overall_verdict']} & {ev['defect_profile']['defect_counts']}", file=sys.stderr)
                all_ok = False

    print(f"\nSelftest 完成，产物位于: {out_root}")
    return 0 if all_ok else 1


def _add_common_verify_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--base-url", required=True, help="目标 API Base URL（例如 https://api.vendor.com）")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"目标模型名（默认 {DEFAULT_MODEL}）")
    p.add_argument("--tier", choices=["smoke", "baseline", "full", "retest92"], default="full", help="测试档位（默认 full）")
    p.add_argument("--protocols", default="auto", help="协议列表: auto 或逗号分隔 chat,responses,messages")
    p.add_argument("--chat-path", default=PROTOCOL_PATHS["chat"], help="Chat 协议路径")
    p.add_argument("--responses-path", default=PROTOCOL_PATHS["responses"], help="Responses 协议路径")
    p.add_argument("--messages-path", default=PROTOCOL_PATHS["messages"], help="Messages 协议路径")
    p.add_argument("--concurrency", type=int, default=4, help="功能用例并发数（默认 4）")
    p.add_argument("--ttft-mode", choices=["quick", "full", "skip"], default=None, help="TTFT 模式: quick(16k/64k/100k) | full(全部5档) | skip")
    p.add_argument("--ttft-samples", type=int, default=None, help="每档冷请求样本数（默认 10，smoke 默认 2）")
    p.add_argument("--cache-wait", type=float, default=None, help="缓存 Warm→Probe 等待秒数（默认 30）")
    p.add_argument("--skip-cache", action="store_true", help="跳过 70k 缓存验证")
    p.add_argument("--stress-concurrency", default=None, help="阶梯并发压测梯度（如 1,4,8,16）")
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
        description="Kimi K3.1 Pro API 供应商自测基线验收、92+ 项缺陷复测与 SLA 压测工具（纯 Python 3.12 标准库）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # remote-run (PRIMARY RECOMMENDED ENTRYPOINT -> executes on knl-pc!)
    p_rem = sub.add_parser("remote-run", help="同步至 knl-pc 远端执行验证/压测/监控并拉回全套报告（推荐默认入口）")
    _add_common_verify_args(p_rem)
    p_rem.add_argument("--host", default="knl-pc", help="SSH 远端压测主机（默认 knl-pc）")
    p_rem.add_argument("--remote-dir", default="~/work/kimi-api-check", help="远端仓库路径（默认 ~/work/kimi-api-check）")
    p_rem.add_argument("--local-runs-dir", default="./runs", help="本地拉回报告根目录（默认 ./runs）")
    p_rem.add_argument("--run-id", default=None, help="自定义 Run ID")
    p_rem.add_argument("--no-sync", action="store_true", help="跳过同步步骤直接执行远端已有代码")
    p_rem.set_defaults(func=_cmd_remote_run)

    # verify (local execution — run directly on knl-pc or invoked by remote-run)
    p_ver = sub.add_parser("verify", help="在当前主机执行验证与监控（由 remote-run 在 knl-pc 上调用）")
    _add_common_verify_args(p_ver)
    p_ver.add_argument("--api-key-stdin", action="store_true", help="从 stdin 第一行读取 KIMI_API_KEY（避免出现在进程参数中）")
    p_ver.add_argument("--token-scale", type=float, default=1.0, help="Prompt 长度缩放比例（仅测试/调试用，默认 1.0）")
    p_ver.add_argument("--yuanji-dir", default=None, help="指定 yuanji-sla-benchmark 仓库目录")
    p_ver.add_argument("--node-label", default="knl-pc", help="报告中展示的执行节点名")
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
    p_st = sub.add_parser("selftest", help="启动内置 Mock Kimi K3.1 Pro 服务端执行端到端自测（支持 passing & defect 双模式）")
    p_st.add_argument("--mode", choices=["passing", "defect", "both"], default="both", help="自测模式（默认 both）")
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
