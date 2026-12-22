"""Strict 1-to-1 evaluator for 《Kimi-K3.1-Pro 供应商自测基线标准》 (Chapters 1 ~ 6)."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from .baselines import (
    ARXIVMATH_BASELINE,
    CACHE_BASELINE,
    CHECKLIST_ITEMS,
    COMPATIBILITY_GROUPS,
    KNOWN_DIFFERENCES,
    TTFT_BUCKETS,
)


def evaluate_arxivmath(
    score: Optional[float],
    eval_detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate Section 一、效果要求 (arxivmath, official=64.7959, diff <= 5%)."""
    detail = dict(eval_detail or {})
    if score is None and isinstance(detail.get("score"), (int, float)):
        score = float(detail["score"])

    if score is None:
        return {
            "executed": False,
            "dataset": ARXIVMATH_BASELINE["dataset"],
            "score": None,
            "official_score": ARXIVMATH_BASELINE["official_score"],
            "min_pass_score": ARXIVMATH_BASELINE["min_pass_score"],
            "max_diff_pct": ARXIVMATH_BASELINE["max_diff_pct"],
            "diff_pct": None,
            "required": ARXIVMATH_BASELINE["required"],
            "url": ARXIVMATH_BASELINE["url"],
            "status": "NOT_RUN",
            "verdict_label": "未执行（缺证据不算通过）",
            "reason": detail.get("error")
            or "本次未执行 arxivmath 评测或未传入实测分数（可通过 --run-arxivmath 或 --arxivmath-eval-dir 注入）；按规范缺证据不计入通过。",
            "detail": detail,
        }

    official = ARXIVMATH_BASELINE["official_score"]
    diff_pct = round((score - official) * 100.0 / official, 2)
    passed = score >= ARXIVMATH_BASELINE["min_pass_score"]
    return {
        "executed": True,
        "dataset": ARXIVMATH_BASELINE["dataset"],
        "score": round(score, 4),
        "official_score": official,
        "min_pass_score": ARXIVMATH_BASELINE["min_pass_score"],
        "max_diff_pct": ARXIVMATH_BASELINE["max_diff_pct"],
        "diff_pct": diff_pct,
        "required": ARXIVMATH_BASELINE["required"],
        "url": ARXIVMATH_BASELINE["url"],
        "status": "PASS" if passed else "FAIL",
        "verdict_label": "达标" if passed else "不达标",
        "reason": f"实测 {score:.4f} vs 原厂 {official:.4f}（差异 {diff_pct:+.2f}%，要求差异 ≤ 5% 即 ≥ {ARXIVMATH_BASELINE['min_pass_score']:.4f}）",
        "detail": detail,
    }


def evaluate_compat_14(
    cases: List[Dict[str, Any]],
    protocols: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Evaluate Section 二、功能兼容性要求 (#1 ~ #14) with SEPARATE functional & compatibility verdicts."""
    rows: List[Dict[str, Any]] = []
    for grp in COMPATIBILITY_GROUPS:
        gkey = grp["key"]
        items = [c for c in cases if c.get("compat_group") == gkey]
        passed = sum(1 for c in items if c.get("status") == "passed")
        failed = sum(1 for c in items if c.get("status") == "failed")
        observed = sum(1 for c in items if c.get("status") == "observed")
        skipped = sum(1 for c in items if c.get("status") == "skipped")
        blocked = sum(1 for c in items if c.get("status") == "blocked")
        executed = passed + failed + observed + blocked

        must_fail = [c for c in items if c.get("status") == "failed" and c.get("level") == "必过"]
        silent_ignores = [c for c in items if (c.get("meta") or {}).get("silent_ignore_suspect")]

        if executed == 0:
            func_verdict = "未执行"
            compat_verdict = "未执行"
            note = "缺证据不算通过（无已执行用例）"
        elif blocked > 0 and failed == 0:
            func_verdict = "受阻"
            compat_verdict = "受阻"
            note = f"存在 {blocked} 项环境/鉴权/限流阻断，缺证据阻断准出"
        elif gkey == "long_task":
            func_verdict = "部分验证(观察)" if failed == 0 else "不达标"
            compat_verdict = "需独立1h证据" if failed == 0 else "不一致"
            note = "短样本探针已执行，但规范要求必须提供独立 1 小时超长任务链路证据，当前不宣称 1h 超时已验收。"
        else:
            if len(must_fail) == 0 and failed == 0:
                func_verdict = "达标"
                compat_verdict = "对齐" if (observed == 0 and not silent_ignores) else "基本对齐(含观察项)"
            else:
                pos_failures = [c for c in items if c.get("status") == "failed" and "应拒绝" not in c.get("name", "")]
                func_verdict = "达标(功能可用)" if (not pos_failures and passed > 0) else "不达标"
                compat_verdict = "存在偏差"

            parts = [f"执行 {executed} 项：通过 {passed} / 失败 {failed} / 观察 {observed} / 跳过 {skipped} / 阻塞 {blocked}"]
            if silent_ignores:
                parts.append(f"疑似静默忽略参数 {len(silent_ignores)} 项")
            note = "；".join(parts)

        proto_cov = {}
        for proto in ("chat", "responses", "messages"):
            p_status = (protocols.get(proto) or {}).get("status", "skipped")
            p_items = [c for c in items if c.get("protocol") == proto]
            if p_status == "not_supported":
                proto_cov[proto] = "N/A(未开放)"
            elif p_status == "skipped":
                proto_cov[proto] = "未启用"
            elif not p_items:
                proto_cov[proto] = "—"
            else:
                p_fail = sum(1 for x in p_items if x.get("status") == "failed")
                p_pass = sum(1 for x in p_items if x.get("status") == "passed")
                proto_cov[proto] = f"{p_pass}/{len(p_items)}" + (" ✗" if p_fail else " ✓")

        rows.append(
            {
                "id": grp["id"],
                "key": gkey,
                "name": grp["name"],
                "requirement": grp["requirement"],
                "case_ids": [c["case_id"] for c in items],
                "executed": executed,
                "passed": passed,
                "failed": failed,
                "observed": observed,
                "skipped": skipped,
                "blocked": blocked,
                "functional_verdict": func_verdict,
                "compatibility_verdict": compat_verdict,
                "protocol_coverage": proto_cov,
                "note": note,
            }
        )
    return rows


def build_ttft_5_buckets_view(ttft_tpot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return ALL 5 PDF TTFT buckets in exact PDF order, marking unexecuted buckets explicitly."""
    by_id = {b["id"]: b for b in (ttft_tpot.get("buckets") or [])}
    mode = ttft_tpot.get("mode", "skip")
    out: List[Dict[str, Any]] = []
    for spec in TTFT_BUCKETS:
        rec = by_id.get(spec["id"])
        if rec:
            out.append({**rec, "executed": True, "status": "PASS" if rec.get("passed") else "FAIL"})
        else:
            note = "quick 档按 Checklist #3 仅测 16k/64k/100k（如需测全 5 档请用 --ttft-mode full）" if mode == "quick" else "未执行"
            out.append(
                {
                    "id": spec["id"],
                    "label": spec["label"],
                    "nominal_target_tokens": spec["target_tokens"],
                    "official_avg_ms": spec["official_avg_ms"],
                    "official_p90_ms": spec["official_p90_ms"],
                    "pass_avg_ms": spec["pass_avg_ms"],
                    "pass_p90_ms": spec["pass_p90_ms"],
                    "executed": False,
                    "samples_requested": 0,
                    "samples_succeeded": 0,
                    "actual_avg_ms": None,
                    "actual_p50_ms": None,
                    "actual_p90_ms": None,
                    "avg_vs_official_pct": None,
                    "p90_vs_official_pct": None,
                    "status": "NOT_RUN",
                    "passed": None,
                    "note": note,
                    "samples": [],
                }
            )
    return out


def evaluate_checklist_4(
    protocols: Dict[str, Dict[str, Any]],
    cases: List[Dict[str, Any]],
    ttft_tpot: Dict[str, Any],
    cache_res: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Evaluate Section 六、自测 Checklist (exact 4 items from the PDF)."""
    chat_p = protocols.get("chat") or {}
    c1_pass = chat_p.get("status") == "available" and chat_p.get("http_status") == 200 and (chat_p.get("stream_ok") is not False)
    c1_status = "PASS" if c1_pass else ("BLOCKED" if chat_p.get("status") == "blocked" else "FAIL")
    c1_detail = chat_p.get("reason") or "未执行探活"

    executed_cases = [c for c in cases if c.get("status") != "skipped"]
    must_failed = [c for c in executed_cases if c.get("status") == "failed" and c.get("level") == "必过"]
    blocked_cases = [c for c in executed_cases if c.get("status") == "blocked"]
    if not executed_cases:
        c2_status = "NOT_RUN"
        c2_detail = "未执行原厂行为一致性用例（缺证据不算通过）"
    elif blocked_cases:
        c2_status = "BLOCKED"
        c2_detail = f"存在 {len(blocked_cases)} 项阻塞用例，无法证明行为一致"
    elif must_failed:
        c2_status = "FAIL"
        c2_detail = f"共执行 {len(executed_cases)} 项，{len(must_failed)} 项必过用例失败（存在参数改写/协议偏差）"
    else:
        obs = sum(1 for c in executed_cases if c.get("status") == "observed")
        c2_status = "PASS"
        c2_detail = f"共执行 {len(executed_cases)} 项，全部必过项通过（含 {obs} 项观察项）"

    if not ttft_tpot.get("executed"):
        c3_status = "NOT_RUN"
        c3_detail = "未执行 TTFT/TPOT 自测（缺证据不算通过）"
    elif ttft_tpot.get("all_passed"):
        tpot = ttft_tpot.get("tpot") or {}
        c3_status = "PASS"
        c3_detail = f"已测 {len(ttft_tpot.get('buckets', []))} 档 TTFT 与 TPOT(avg={tpot.get('avg_ms')}ms, P50={tpot.get('p50_ms')}ms, P90={tpot.get('p90_ms')}ms) 均达标"
    else:
        bad_b = [b["id"] for b in ttft_tpot.get("buckets", []) if not b.get("passed")]
        tpot_ok = (ttft_tpot.get("tpot") or {}).get("passed")
        c3_status = "FAIL"
        parts = []
        if bad_b:
            parts.append(f"TTFT 不达标分档: {', '.join(bad_b)}")
        if not tpot_ok:
            tpot = ttft_tpot.get("tpot") or {}
            parts.append(f"TPOT 不达标 (avg={tpot.get('avg_ms')}ms, P50={tpot.get('p50_ms')}ms, P90={tpot.get('p90_ms')}ms)")
        c3_detail = "；".join(parts) or "TTFT/TPOT 未达标"

    if not cache_res.get("executed"):
        c4_status = "NOT_RUN"
        c4_detail = "未执行 70k Warm→30s→Probe 缓存验证（缺证据不算通过）"
    elif cache_res.get("passed"):
        c4_status = "PASS"
        c4_detail = cache_res.get("reason") or "缓存命中率与 TTL 均达标"
    else:
        c4_status = "FAIL"
        c4_detail = cache_res.get("reason") or "缓存验证未达标"

    statuses = [c1_status, c2_status, c3_status, c4_status]
    details = [c1_detail, c2_detail, c3_detail, c4_detail]
    return [{**item, "status": st, "detail": det} for item, st, det in zip(CHECKLIST_ITEMS, statuses, details)]


def evaluate_run(run_data: Dict[str, Any]) -> Dict[str, Any]:
    """Produce complete evaluation block aligned 1-to-1 with the PDF baseline standard."""
    meta = run_data.get("meta") or {}
    protocols = run_data.get("protocols") or {}
    cases = run_data.get("cases") or []
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    req_model = meta.get("model", "kimi-k3.1-pro")
    arxiv_score = meta.get("arxivmath_score")
    arxiv_detail = run_data.get("arxivmath_eval") or {}

    arxiv = evaluate_arxivmath(arxiv_score, arxiv_detail)
    compat_14 = evaluate_compat_14(cases, protocols)
    ttft_5_view = build_ttft_5_buckets_view(ttft_tpot)
    checklist = evaluate_checklist_4(protocols, cases, ttft_tpot, cache_res)

    echoes = Counter(c["model_echo"] for c in cases if c.get("model_echo"))
    for p in protocols.values():
        if p.get("model_echo"):
            echoes[p["model_echo"]] += 1
    mismatched_echoes = {m: cnt for m, cnt in echoes.items() if m.lower() != req_model.lower()}
    silent_ignores = [c for c in cases if (c.get("meta") or {}).get("silent_ignore_suspect")]

    counts = {
        "defined": len(cases),
        "executed": sum(1 for c in cases if c.get("status") != "skipped"),
        "passed": sum(1 for c in cases if c.get("status") == "passed"),
        "failed": sum(1 for c in cases if c.get("status") == "failed"),
        "observed": sum(1 for c in cases if c.get("status") == "observed"),
        "skipped": sum(1 for c in cases if c.get("status") == "skipped"),
        "blocked": sum(1 for c in cases if c.get("status") == "blocked"),
    }

    checklist_all_pass = all(x["status"] == "PASS" for x in checklist)
    checklist_any_fail = any(x["status"] in ("FAIL", "BLOCKED") for x in checklist)
    model_echo_ok = len(mismatched_echoes) == 0 and len(echoes) > 0

    if checklist_all_pass and arxiv["status"] == "PASS" and model_echo_ok:
        overall_verdict = "PASS"
        overall_label = "自测基线全部达标（效果 + 14项功能兼容 + TTFT/TPOT + 缓存 + 4项Checklist）"
    elif checklist_all_pass and arxiv["status"] == "NOT_RUN" and model_echo_ok:
        overall_verdict = "CONDITIONAL_PASS"
        overall_label = "条件通过（4 项自测 Checklist 全过；尚缺 arxivmath 效果分证据）"
    elif checklist_any_fail or arxiv["status"] == "FAIL" or (echoes and not model_echo_ok):
        reasons = []
        if arxiv["status"] == "FAIL":
            reasons.append("arxivmath 未达标")
        if not model_echo_ok and echoes:
            reasons.append(f"model 回显不一致({list(mismatched_echoes.keys())})")
        bad_gates = [f"#{x['id']} {x['name']}" for x in checklist if x["status"] in ("FAIL", "BLOCKED")]
        if bad_gates:
            reasons.append("未过关口: " + "、".join(bad_gates))
        overall_verdict = "FAIL"
        overall_label = "不通过（" + "；".join(reasons) + "）"
    else:
        overall_verdict = "INCOMPLETE"
        overall_label = "证据不完整（存在未执行必验项，按规范缺证据不算通过）"

    req_id_locs = Counter()
    for c in cases:
        for rid in c.get("request_ids") or []:
            req_id_locs[rid.get("location", "unknown")] += 1

    return {
        "overall_verdict": overall_verdict,
        "overall_label": overall_label,
        "arxivmath": arxiv,
        "compat_14": compat_14,
        "compat_14_covered": sum(1 for g in compat_14 if g["executed"] > 0),
        "ttft_5_buckets": ttft_5_view,
        "checklist_4": checklist,
        "counts": counts,
        "model_echoes": dict(echoes),
        "model_echo_consistent": model_echo_ok,
        "silent_param_ignore_count": len(silent_ignores),
        "known_differences": KNOWN_DIFFERENCES,
        "request_id_locations": dict(req_id_locs),
    }
