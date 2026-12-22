"""Doc 1 TTFT/TPOT cold-request benchmarks, 70k Warm->30s->Probe cache test, and stepped concurrency SLA stress engine."""

from __future__ import annotations

import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional

from .baselines import CACHE_BASELINE, TPOT_BASELINE, TTFT_BUCKETS
from .http_client import ApiResponse, HttpClient


def percentile(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return round(s[0], 2)
    idx = (len(s) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(s[lo], 2)
    frac = idx - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 2)


def avg_or_none(values: List[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def build_synthetic_prompt(target_tokens: int, unique_salt: str, scale: float = 1.0) -> str:
    """Build deterministic ~target_tokens prompt (~3.6 chars/token mix of English & Chinese).
    Every cold request gets a distinct unique_salt at the VERY BEGINNING so prefix caching cannot hit!
    """
    eff_tokens = max(64, int(target_tokens * scale))
    target_chars = int(eff_tokens * 3.6)
    header = (
        f"[COLD_NONCE={unique_salt}][TS={time.time_ns()}] "
        "Please read the technical telemetry log below and summarize the key stability metric in 3 concise sentences.\n"
    )
    # Use deterministic non-trivial lines with incrementing indices to avoid pathological compression
    lines: List[str] = [header]
    cur = len(header)
    idx = 0
    while cur < target_chars:
        idx += 1
        seg = (
            f"Record-{idx:06d}-{unique_salt[:4]}: Kimi K3.1 Pro distributed inference latency telemetry "
            f"shard={(idx % 32):02d} prefill_stage={(idx % 7)} kv_block={(idx * 13) % 997} "
            f"状态正常，执行吞吐稳定观测记录，用于构造冷启动上下文长度分档基准样本。\n"
        )
        lines.append(seg)
        cur += len(seg)
    return "".join(lines)[:target_chars]


def build_cache_warm_prefix(target_tokens: int, seed: str, scale: float = 1.0) -> str:
    """Build deterministic byte-exact ~70k token prefix for Warm -> Wait -> Probe cache test."""
    eff_tokens = max(256, int(target_tokens * scale))
    target_chars = int(eff_tokens * 3.6)
    header = (
        f"[KIMI_CACHE_WARM_PREFIX_SEED={seed}] "
        "Below is a long reference architecture handbook for KV Prefix Cache retention verification.\n"
    )
    lines: List[str] = [header]
    cur = len(header)
    idx = 0
    while cur < target_chars:
        idx += 1
        seg = (
            f"Chapter-{idx:05d}: Service Architecture & KV Prefix Cache Specification — "
            f"segment_hash={((idx * 2654435761) & 0xFFFF):04x}, protocol=chat/responses/messages, "
            f"验证长前缀在 30 秒 TTL 窗口后仍保持高命中率（≥85%），避免路由打散导致缓存失效。\n"
        )
        lines.append(seg)
        cur += len(seg)
    return "".join(lines)[:target_chars]


def run_ttft_tpot_benchmark(
    client: HttpClient,
    chat_path: str,
    model: str,
    *,
    mode: str = "quick",  # quick (16k/64k/100k) | full (all 5) | skip
    samples_per_bucket: int = 10,
    token_scale: float = 1.0,
    max_tokens: int = 256,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run Doc 1 cold-request TTFT & TPOT benchmark."""
    if mode == "skip":
        return {
            "executed": False,
            "mode": "skip",
            "samples_per_bucket": 0,
            "buckets": [],
            "tpot": {
                "executed": False,
                "sample_count": 0,
                "avg_ms": None,
                "p50_ms": None,
                "p90_ms": None,
                "pass_avg": None,
                "pass_p50": None,
                "pass_p90": None,
                "passed": None,
            },
            "ttft_passed": None,
            "all_passed": None,
        }

    selected = [b for b in TTFT_BUCKETS if (mode == "full" or b["quick_tier"])]
    bucket_results: List[Dict[str, Any]] = []
    all_tpots: List[float] = []
    any_ttft_failed = False

    for b in selected:
        ttfts: List[float] = []
        tpots: List[float] = []
        e2es: List[float] = []
        prompts: List[int] = []
        outputs: List[int] = []
        cached_hits = 0
        success_count = 0
        errors: List[str] = []
        sample_records: List[Dict[str, Any]] = []

        for i in range(samples_per_bucket):
            salt = uuid.uuid4().hex
            prompt_text = build_synthetic_prompt(b["target_tokens"], salt, scale=token_scale)
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt_text}],
                "stream": True,
                "stream_options": {"include_usage": True},
                "max_completion_tokens": max_tokens,
            }
            res = client.request("chat", chat_path, payload, stream=True, timeout_s=180.0)
            if on_event:
                on_event(
                    {
                        "phase": "ttft_tpot",
                        "bucket": b["id"],
                        "sample": i + 1,
                        "total": samples_per_bucket,
                        "status": res.status,
                        "ttft_ms": res.ttft_ms,
                        "tpot_ms": res.tpot_ms,
                        "e2e_ms": res.e2e_ms,
                        "prompt_tokens": res.prompt_tokens,
                        "cached_tokens": res.cached_tokens,
                    }
                )
            ok = res.status == 200 and not res.has_fatal_error() and res.ttft_ms is not None
            err_msg = None if ok else (res.transport_error or res.stream_error or res.http200_error_body or f"HTTP {res.status}")
            sample_records.append(
                {
                    "index": i + 1,
                    "ok": ok,
                    "http_status": res.status,
                    "ttft_ms": res.ttft_ms,
                    "tpot_ms": res.tpot_ms,
                    "e2e_ms": res.e2e_ms,
                    "prompt_tokens": res.prompt_tokens,
                    "output_tokens": res.output_tokens,
                    "cached_tokens": res.cached_tokens,
                    "request_ids": res.request_ids,
                    "error": err_msg,
                }
            )
            if ok:
                success_count += 1
                ttfts.append(res.ttft_ms)  # type: ignore[arg-type]
                e2es.append(res.e2e_ms)
                if res.tpot_ms is not None:
                    tpots.append(res.tpot_ms)
                    all_tpots.append(res.tpot_ms)
                if res.prompt_tokens is not None:
                    prompts.append(res.prompt_tokens)
                if res.output_tokens is not None:
                    outputs.append(res.output_tokens)
                if res.cached_tokens and res.cached_tokens > 0:
                    cached_hits += 1
            else:
                errors.append(err_msg or f"HTTP {res.status}")

        avg_ttft = avg_or_none(ttfts)
        p50_ttft = percentile(ttfts, 50)
        p90_ttft = percentile(ttfts, 90)
        avg_diff_pct = (
            round((avg_ttft - b["official_avg_ms"]) * 100.0 / b["official_avg_ms"], 2)
            if avg_ttft is not None
            else None
        )
        p90_diff_pct = (
            round((p90_ttft - b["official_p90_ms"]) * 100.0 / b["official_p90_ms"], 2)
            if p90_ttft is not None
            else None
        )
        pass_avg = (avg_ttft is not None and avg_ttft <= b["pass_avg_ms"])
        pass_p90 = (p90_ttft is not None and p90_ttft <= b["pass_p90_ms"])
        bucket_pass = (success_count == samples_per_bucket and pass_avg and pass_p90)
        if not bucket_pass:
            any_ttft_failed = True

        bucket_results.append(
            {
                "id": b["id"],
                "label": b["label"],
                "target_tokens": int(b["target_tokens"] * token_scale),
                "nominal_target_tokens": b["target_tokens"],
                "samples_requested": samples_per_bucket,
                "samples_succeeded": success_count,
                "avg_prompt_tokens": avg_or_none([float(x) for x in prompts]),
                "avg_output_tokens": avg_or_none([float(x) for x in outputs]),
                "unexpected_cache_hits": cached_hits,
                "official_avg_ms": b["official_avg_ms"],
                "official_p90_ms": b["official_p90_ms"],
                "pass_avg_ms": b["pass_avg_ms"],
                "pass_p90_ms": b["pass_p90_ms"],
                "actual_avg_ms": avg_ttft,
                "actual_p50_ms": p50_ttft,
                "actual_p90_ms": p90_ttft,
                "actual_avg_e2e_ms": avg_or_none(e2es),
                "actual_avg_tpot_ms": avg_or_none(tpots),
                "avg_vs_official_pct": avg_diff_pct,
                "p90_vs_official_pct": p90_diff_pct,
                "pass_avg": pass_avg,
                "pass_p90": pass_p90,
                "passed": bucket_pass,
                "errors": errors[:5],
                "samples": sample_records,
            }
        )

    tpot_avg = avg_or_none(all_tpots)
    tpot_p50 = percentile(all_tpots, 50)
    tpot_p90 = percentile(all_tpots, 90)
    tpot_pass_avg = (tpot_avg is not None and tpot_avg <= TPOT_BASELINE["avg"]["pass_ms"])
    tpot_pass_p50 = (tpot_p50 is not None and tpot_p50 <= TPOT_BASELINE["p50"]["pass_ms"])
    tpot_pass_p90 = (tpot_p90 is not None and tpot_p90 <= TPOT_BASELINE["p90"]["pass_ms"])
    tpot_passed = bool(all_tpots) and tpot_pass_avg and tpot_pass_p50 and tpot_pass_p90

    ttft_passed = bool(bucket_results) and (not any_ttft_failed)
    return {
        "executed": True,
        "mode": mode,
        "samples_per_bucket": samples_per_bucket,
        "token_scale": token_scale,
        "buckets": bucket_results,
        "tpot": {
            "executed": bool(all_tpots),
            "sample_count": len(all_tpots),
            "avg_ms": tpot_avg,
            "p50_ms": tpot_p50,
            "p90_ms": tpot_p90,
            "official_avg_ms": TPOT_BASELINE["avg"]["official_ms"],
            "official_p50_ms": TPOT_BASELINE["p50"]["official_ms"],
            "official_p90_ms": TPOT_BASELINE["p90"]["official_ms"],
            "pass_avg_ms": TPOT_BASELINE["avg"]["pass_ms"],
            "pass_p50_ms": TPOT_BASELINE["p50"]["pass_ms"],
            "pass_p90_ms": TPOT_BASELINE["p90"]["pass_ms"],
            "pass_avg": tpot_pass_avg,
            "pass_p50": tpot_pass_p50,
            "pass_p90": tpot_pass_p90,
            "passed": tpot_passed,
        },
        "ttft_passed": ttft_passed,
        "all_passed": ttft_passed and tpot_passed,
    }


def run_cache_ttl_verification(
    client: HttpClient,
    chat_path: str,
    model: str,
    *,
    wait_seconds: float = 30.0,
    token_scale: float = 1.0,
    skip: bool = False,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run Doc 1 Section 5 & Checklist #4: ~70k Warm -> wait 30s -> byte-exact Probe."""
    if skip:
        return {"executed": False, "passed": None, "reason": "已跳过缓存验证"}

    seed = uuid.uuid4().hex[:10]
    prefix = build_cache_warm_prefix(CACHE_BASELINE["warm_target_tokens"], seed, scale=token_scale)

    warm_payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": prefix + "\n\n请简短回复“WARM_OK”。"},
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": 256,
    }
    if on_event:
        on_event({"phase": "cache", "step": "warm_start", "target_tokens": int(CACHE_BASELINE["warm_target_tokens"] * token_scale)})

    r_warm = client.request("chat", chat_path, warm_payload, stream=True, timeout_s=240.0)
    if r_warm.status != 200 or r_warm.has_fatal_error():
        return {
            "executed": True,
            "passed": False,
            "warm_http": r_warm.status,
            "warm_e2e_ms": r_warm.e2e_ms,
            "warm_ttft_ms": r_warm.ttft_ms,
            "warm_request_ids": r_warm.request_ids,
            "probe_http": None,
            "wait_seconds": wait_seconds,
            "hit_rate_pct": None,
            "ttl_ok": False,
            "reason": f"Warm 请求失败: {r_warm.transport_error or r_warm.stream_error or f'HTTP {r_warm.status}'}",
        }

    if wait_seconds > 0:
        if on_event:
            on_event({"phase": "cache", "step": "waiting", "wait_seconds": wait_seconds})
        time.sleep(wait_seconds)

    # Byte-exact messages[0] + assistant + user tail (Doc 1 Section 5 exact procedure)
    probe_payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": prefix + "\n\n请简短回复“WARM_OK”。"},
            {"role": "assistant", "content": r_warm.text_content or "WARM_OK"},
            {"role": "user", "content": "请简短回复“PROBE_OK”，确认上下文已命中。"},
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_completion_tokens": 256,
    }
    r_probe = client.request("chat", chat_path, probe_payload, stream=True, timeout_s=240.0)
    if r_probe.status != 200 or r_probe.has_fatal_error():
        return {
            "executed": True,
            "passed": False,
            "warm_http": r_warm.status,
            "warm_e2e_ms": r_warm.e2e_ms,
            "warm_ttft_ms": r_warm.ttft_ms,
            "warm_prompt_tokens": r_warm.prompt_tokens,
            "warm_cache_write_tokens": r_warm.cache_write_tokens,
            "warm_request_ids": r_warm.request_ids,
            "probe_http": r_probe.status,
            "probe_e2e_ms": r_probe.e2e_ms,
            "probe_request_ids": r_probe.request_ids,
            "wait_seconds": wait_seconds,
            "hit_rate_pct": None,
            "ttl_ok": False,
            "reason": f"Probe 请求失败: {r_probe.transport_error or r_probe.stream_error or f'HTTP {r_probe.status}'}",
        }

    pt = r_probe.prompt_tokens
    ct = r_probe.cached_tokens
    cw = r_warm.cache_write_tokens
    if pt is None or pt <= 0 or ct is None:
        return {
            "executed": True,
            "passed": False,
            "warm_http": r_warm.status,
            "probe_http": r_probe.status,
            "warm_prompt_tokens": r_warm.prompt_tokens,
            "warm_cache_write_tokens": cw,
            "warm_ttft_ms": r_warm.ttft_ms,
            "warm_e2e_ms": r_warm.e2e_ms,
            "warm_request_ids": r_warm.request_ids,
            "probe_prompt_tokens": pt,
            "probe_cached_tokens": ct,
            "probe_ttft_ms": r_probe.ttft_ms,
            "probe_e2e_ms": r_probe.e2e_ms,
            "probe_request_ids": r_probe.request_ids,
            "wait_seconds": wait_seconds,
            "hit_rate_pct": None,
            "ttl_ok": False,
            "reason": "Probe 响应缺少 prompt_tokens 或 cached_tokens（缺失与 0 分开记录，缺证据不算通过）",
        }

    hit_rate_pct = round(ct * 100.0 / pt, 2)
    diff_vs_official = round(hit_rate_pct - CACHE_BASELINE["official_hit_rate_pct"], 2)
    # Pass criteria: hit_rate >= 85% (which also satisfies >= 80% probe and <= 5% below 89.4%) and TTL wait >= 30s (or selftest override)
    hit_pass = hit_rate_pct >= CACHE_BASELINE["min_hit_rate_pct"]
    checklist_diff_pass = abs(min(0.0, diff_vs_official)) <= CACHE_BASELINE["checklist_max_diff_pct"]
    ttl_ok = hit_rate_pct >= CACHE_BASELINE["probe_min_hit_rate_pct"]
    ttft_speedup = (
        round(r_warm.ttft_ms / r_probe.ttft_ms, 2)
        if (r_warm.ttft_ms and r_probe.ttft_ms and r_probe.ttft_ms > 0)
        else None
    )

    passed = hit_pass and checklist_diff_pass and ttl_ok
    reason = (
        f"Warm({r_warm.prompt_tokens} tok) → 等待 {wait_seconds}s → Probe 命中率 {hit_rate_pct}% "
        f"(cached={ct}/{pt}, vs 原厂 89.4% 差 {diff_vs_official:+.2f}%)"
    )
    if on_event:
        on_event({"phase": "cache", "step": "done", "hit_rate_pct": hit_rate_pct, "passed": passed})

    return {
        "executed": True,
        "passed": passed,
        "warm_http": r_warm.status,
        "probe_http": r_probe.status,
        "warm_prompt_tokens": r_warm.prompt_tokens,
        "warm_cache_write_tokens": cw,
        "warm_ttft_ms": r_warm.ttft_ms,
        "warm_e2e_ms": r_warm.e2e_ms,
        "warm_request_ids": r_warm.request_ids,
        "probe_prompt_tokens": pt,
        "probe_cached_tokens": ct,
        "probe_ttft_ms": r_probe.ttft_ms,
        "probe_e2e_ms": r_probe.e2e_ms,
        "probe_request_ids": r_probe.request_ids,
        "ttft_speedup_x": ttft_speedup,
        "wait_seconds": wait_seconds,
        "ttl_certified_30s": wait_seconds >= 30.0 and ttl_ok,
        "hit_rate_pct": hit_rate_pct,
        "official_hit_rate_pct": CACHE_BASELINE["official_hit_rate_pct"],
        "min_hit_rate_pct": CACHE_BASELINE["min_hit_rate_pct"],
        "diff_vs_official_pct": diff_vs_official,
        "hit_pass": hit_pass,
        "checklist_diff_pass": checklist_diff_pass,
        "ttl_ok": ttl_ok,
        "reason": reason,
    }


def run_stepped_sla_stress(
    client: HttpClient,
    chat_path: str,
    model: str,
    *,
    concurrency_levels: List[int],
    requests_per_level: int = 8,
    prompt_tokens: int = 2048,
    max_tokens: int = 128,
    token_scale: float = 1.0,
    sla_ttft_ms: float = 3434.0,
    sla_tpot_ms: float = 33.0,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Built-in pure-Python stepped concurrency SLA stress engine measuring KPI, Goodput & Roofline."""
    if not concurrency_levels:
        return {"executed": False, "levels": [], "roofline": {}}

    levels_out: List[Dict[str, Any]] = []
    best_goodput_tps = 0.0
    roofline_concurrency = concurrency_levels[0]
    knee_concurrency: Optional[int] = None

    for c in concurrency_levels:
        n_reqs = max(c, requests_per_level)
        # Use 2 shared prefix pools + unique suffix to reflect realistic mixed workload
        shared_prefix = build_cache_warm_prefix(prompt_tokens, f"stress-c{c}", scale=token_scale)

        def _one(idx: int) -> ApiResponse:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": shared_prefix},
                    {"role": "user", "content": f"[Req-{idx}-{uuid.uuid4().hex[:6]}] 请用约 60 字总结分布式推理的高可用要点。"},
                ],
                "stream": True,
                "stream_options": {"include_usage": True},
                "max_completion_tokens": max_tokens,
            }
            return client.request("chat", chat_path, payload, stream=True, timeout_s=180.0)

        t_start = time.perf_counter()
        responses: List[ApiResponse] = []
        with ThreadPoolExecutor(max_workers=c) as ex:
            futs = [ex.submit(_one, i) for i in range(n_reqs)]
            for fut in as_completed(futs):
                responses.append(fut.result())
        wall_s = max(0.001, time.perf_counter() - t_start)

        ok_res = [r for r in responses if r.status == 200 and not r.has_fatal_error()]
        err_429 = sum(1 for r in responses if r.status == 429)
        err_5xx = sum(1 for r in responses if r.status >= 500 or r.transport_error or r.stream_error)
        sr = round(len(ok_res) * 100.0 / max(1, len(responses)), 2)

        ttfts = [r.ttft_ms for r in ok_res if r.ttft_ms is not None]
        tpots = [r.tpot_ms for r in ok_res if r.tpot_ms is not None]
        e2es = [r.e2e_ms for r in ok_res]
        total_out_tok = sum(r.output_tokens or 0 for r in ok_res)
        total_in_tok = sum(r.prompt_tokens or 0 for r in ok_res)
        total_cached_tok = sum(r.cached_tokens or 0 for r in ok_res)

        out_tps = round(total_out_tok / wall_s, 2)
        total_tps = round((total_in_tok + total_out_tok) / wall_s, 2)
        rpm = round(len(ok_res) * 60.0 / wall_s, 2)

        # SLA Goodput: requests satisfying BOTH TTFT <= sla_ttft_ms and TPOT <= sla_tpot_ms
        sla_ok_reqs = [
            r for r in ok_res
            if (r.ttft_ms is not None and r.ttft_ms <= sla_ttft_ms)
            and (r.tpot_ms is None or r.tpot_ms <= sla_tpot_ms)
        ]
        sla_util_pct = round(len(sla_ok_reqs) * 100.0 / max(1, len(responses)), 2)
        sla_goodput_tps = round(sum(r.output_tokens or 0 for r in sla_ok_reqs) / wall_s, 2)
        cache_hit_pct = round(total_cached_tok * 100.0 / total_in_tok, 2) if total_in_tok > 0 else None

        if sla_goodput_tps >= best_goodput_tps:
            best_goodput_tps = sla_goodput_tps
            roofline_concurrency = c
        if knee_concurrency is None and (sr < 99.0 or sla_util_pct < 80.0):
            knee_concurrency = c

        row = {
            "concurrency": c,
            "total_requests": len(responses),
            "success_requests": len(ok_res),
            "success_rate_pct": sr,
            "rate_429_pct": round(err_429 * 100.0 / max(1, len(responses)), 2),
            "rate_5xx_pct": round(err_5xx * 100.0 / max(1, len(responses)), 2),
            "wall_s": round(wall_s, 2),
            "output_tps": out_tps,
            "total_tps": total_tps,
            "rpm": rpm,
            "ttft_avg_ms": avg_or_none(ttfts),
            "ttft_p50_ms": percentile(ttfts, 50),
            "ttft_p90_ms": percentile(ttfts, 90),
            "ttft_p99_ms": percentile(ttfts, 99),
            "tpot_avg_ms": avg_or_none(tpots),
            "tpot_p50_ms": percentile(tpots, 50),
            "tpot_p90_ms": percentile(tpots, 90),
            "tpot_p99_ms": percentile(tpots, 99),
            "e2e_avg_ms": avg_or_none(e2es),
            "e2e_p90_ms": percentile(e2es, 90),
            "sla_utilization_pct": sla_util_pct,
            "sla_goodput_tps": sla_goodput_tps,
            "cache_hit_pct": cache_hit_pct,
        }
        levels_out.append(row)
        if on_event:
            on_event({"phase": "stress", **row})

    return {
        "executed": True,
        "sla_ttft_threshold_ms": sla_ttft_ms,
        "sla_tpot_threshold_ms": sla_tpot_ms,
        "levels": levels_out,
        "roofline": {
            "peak_sla_goodput_tps": best_goodput_tps,
            "optimal_concurrency": roofline_concurrency,
            "knee_concurrency": knee_concurrency,
            "peak_raw_output_tps": max((x["output_tps"] for x in levels_out), default=0.0),
        },
    }
