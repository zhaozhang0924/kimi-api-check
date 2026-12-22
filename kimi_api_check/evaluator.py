"""Strict Doc 1 baseline evaluator, 14-item functional vs compatibility grader, and P0/P1/P2 defect profiler."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from .baselines import (
    ARXIVMATH_BASELINE,
    CACHE_BASELINE,
    CHECKLIST_ITEMS,
    COMPATIBILITY_GROUPS,
    DOC2_DIMENSIONS,
    KNOWN_DIFFERENCES,
)


def evaluate_arxivmath(score: Optional[float]) -> Dict[str, Any]:
    if score is None:
        return {
            "executed": False,
            "score": None,
            "official_score": ARXIVMATH_BASELINE["official_score"],
            "min_pass_score": ARXIVMATH_BASELINE["min_pass_score"],
            "diff_pct": None,
            "status": "NOT_RUN",
            "verdict_label": "未执行（缺证据不算通过）",
            "reason": "本次未传入 arxivmath 实测分数（可通过 --arxivmath-score 或外部评测 JSON 注入）；按规范缺证据不计入通过。",
        }
    official = ARXIVMATH_BASELINE["official_score"]
    diff_pct = round((score - official) * 100.0 / official, 2)
    passed = score >= ARXIVMATH_BASELINE["min_pass_score"]
    return {
        "executed": True,
        "score": round(score, 4),
        "official_score": official,
        "min_pass_score": ARXIVMATH_BASELINE["min_pass_score"],
        "diff_pct": diff_pct,
        "status": "PASS" if passed else "FAIL",
        "verdict_label": "达标" if passed else "不达标",
        "reason": f"实测 {score:.4f} vs 原厂 {official:.4f}（差异 {diff_pct:+.2f}%，要求 ≥ {ARXIVMATH_BASELINE['min_pass_score']:.4f} / 差异 ≤ 5%）",
    }


def evaluate_dimensions(cases: List[Dict[str, Any]], doc2_only: bool = True) -> List[Dict[str, Any]]:
    """Aggregate pass rates across the 11 Doc 2 dimensions for the Radar chart & summary table."""
    subset = [c for c in cases if (not doc2_only or c.get("source") == "doc2")]
    out: List[Dict[str, Any]] = []
    for dim in DOC2_DIMENSIONS:
        items = [c for c in subset if c.get("dimension") == dim["key"]]
        passed = sum(1 for c in items if c.get("status") == "passed")
        failed = sum(1 for c in items if c.get("status") == "failed")
        observed = sum(1 for c in items if c.get("status") == "observed")
        skipped = sum(1 for c in items if c.get("status") == "skipped")
        blocked = sum(1 for c in items if c.get("status") == "blocked")
        executed = passed + failed + observed + blocked
        pass_rate = round(passed * 100.0 / executed, 1) if executed > 0 else 0.0
        out.append(
            {
                "key": dim["key"],
                "label": dim["label"],
                "total": len(items),
                "executed": executed,
                "passed": passed,
                "failed": failed,
                "observed": observed,
                "skipped": skipped,
                "blocked": blocked,
                "pass_rate_pct": pass_rate,
            }
        )
    return out


def evaluate_compat_14(
    cases: List[Dict[str, Any]],
    protocols: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Evaluate Doc 1's 14 compatibility items with SEPARATE functional & compatibility verdicts."""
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

        # Strict rule: missing evidence NEVER passes!
        # Functional verdict focuses on positive capability / end-to-end behavior (必过 / 200 cases)
        # Compatibility verdict focuses on contract alignment (400 rejections, schema/field strictness, observed diffs)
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
            # Doc 1 Item 11: short samples NEVER certify 1-hour timeout
            func_verdict = "部分验证(观察)" if failed == 0 else "不达标"
            compat_verdict = "需独立1h证据" if failed == 0 else "不一致"
            note = "短样本探针已运行，但规范要求必须提供独立 1 小时超长任务链路证据，当前不宣称 1h 超时已验收。"
        else:
            if len(must_fail) == 0 and failed == 0:
                func_verdict = "达标"
                if observed == 0 and not silent_ignores:
                    compat_verdict = "对齐"
                else:
                    compat_verdict = "基本对齐(含观察项)"
            else:
                # Check if failures are purely negative-parameter compatibility rejections vs core feature breakage
                pos_failures = [c for c in items if c.get("status") == "failed" and "应拒绝" not in c.get("name", "")]
                func_verdict = "达标(功能可用)" if (not pos_failures and passed > 0) else "不达标"
                compat_verdict = "存在偏差"

            parts = [f"执行 {executed} 项：通过 {passed} / 失败 {failed} / 观察 {observed} / 跳过 {skipped} / 阻塞 {blocked}"]
            if silent_ignores:
                parts.append(f"疑似静默忽略参数 {len(silent_ignores)} 项")
            note = "；".join(parts)

        # Protocol coverage tag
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


def evaluate_checklist_4(
    protocols: Dict[str, Dict[str, Any]],
    cases: List[Dict[str, Any]],
    ttft_tpot: Dict[str, Any],
    cache_res: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Evaluate Doc 1 Section 6: 4 Mandatory Exit Checklist Gates."""
    chat_p = protocols.get("chat") or {}
    c1_pass = chat_p.get("status") == "available" and chat_p.get("http_status") == 200 and (chat_p.get("stream_ok") is not False)
    c1_status = "PASS" if c1_pass else ("BLOCKED" if chat_p.get("status") == "blocked" else "FAIL")
    c1_detail = chat_p.get("reason") or "未执行探活"

    # Gate 2: 原厂行为一致性（必过项 0 失败、0 阻塞，且至少执行了核心用例）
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
        c2_detail = f"共执行 {len(executed_cases)} 项，全部必过项通过（含 {obs} 项容忍/观察项）"

    # Gate 3: TTFT / TPOT
    if not ttft_tpot.get("executed"):
        c3_status = "NOT_RUN"
        c3_detail = "未执行 TTFT/TPOT 自测（缺证据不算通过）"
    elif ttft_tpot.get("all_passed"):
        tpot = ttft_tpot.get("tpot") or {}
        c3_status = "PASS"
        c3_detail = f"全部 {len(ttft_tpot.get('buckets', []))} 个分档 TTFT 与 TPOT(avg={tpot.get('avg_ms')}ms, P90={tpot.get('p90_ms')}ms) 均达标"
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

    # Gate 4: Cache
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
    out = []
    for item, st, det in zip(CHECKLIST_ITEMS, statuses, details):
        out.append({**item, "status": st, "detail": det})
    return out


def build_defect_and_boundary_profile(
    requested_model: str,
    cases: List[Dict[str, Any]],
    ttft_tpot: Dict[str, Any],
    cache_res: Dict[str, Any],
    stress_res: Dict[str, Any],
    protocols: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Analyze model echo consistency, silent param ignore, thinking authenticity, cache truth, and P0/P1/P2 defects."""
    echoes = Counter(c["model_echo"] for c in cases if c.get("model_echo"))
    for p in protocols.values():
        if p.get("model_echo"):
            echoes[p["model_echo"]] += 1

    mismatched_echoes = {m: cnt for m, cnt in echoes.items() if m.lower() != requested_model.lower()}
    silent_ignores = [c for c in cases if (c.get("meta") or {}).get("silent_ignore_suspect")]

    # Check permanent thinking
    thinking_case = next((c for c in cases if c.get("case_id") == "D2-18"), None)
    if thinking_case is None:
        thinking_status = "not_run"
        thinking_verified = False
    elif thinking_case.get("status") == "passed":
        thinking_status = "verified"
        thinking_verified = True
    else:
        thinking_status = "failed"
        thinking_verified = False

    # Classify defects into P0 / P1 / P2
    defects: List[Dict[str, Any]] = []

    if (protocols.get("chat") or {}).get("status") != "available":
        defects.append(
            {
                "severity": "P0",
                "category": "连通性阻断",
                "title": "Chat 核心协议不可用或探活失败",
                "detail": (protocols.get("chat") or {}).get("reason", "Chat 协议探活未通过"),
                "suggestion": "核对 Base URL 路径、鉴权头与上游网关健康状态。",
            }
        )

    if mismatched_echoes:
        defects.append(
            {
                "severity": "P0",
                "category": "模型一致性 / 防替换核验",
                "title": f"响应回显 model 与请求不一致: {dict(mismatched_echoes)}",
                "detail": f"请求模型为 `{requested_model}`，但实际回显包含 {list(mismatched_echoes.keys())}，需核查是否存在路由映射偏差或异构模型替换。",
                "suggestion": "要求供应商确认实际路由后端与版本指纹，并在响应体回显真实部署模型标识。",
            }
        )

    if not thinking_verified and thinking_case is not None:
        defects.append(
            {
                "severity": "P0",
                "category": "常驻思考契约",
                "title": "默认请求未返回原生 reasoning_content 或缺少有效正文",
                "detail": thinking_case.get("diagnosis", "D2-18 失败"),
                "suggestion": "Kimi K3.1 Pro 原厂为常驻思考模式，检查网关是否剥离 reasoning_content 字段或路由至非思考模型。",
            }
        )

    if silent_ignores:
        names = ", ".join(c["case_id"] for c in silent_ignores[:8])
        defects.append(
            {
                "severity": "P1",
                "category": "网关静默改写/忽略参数",
                "title": f"检测到 {len(silent_ignores)} 项非法固定参数被 HTTP 200 静默放行 ({names})",
                "detail": "原厂对偏离固定值(temperature/top_p/n/penalty)及越界参数严格返回 400；返回 200 表明中转网关可能存在参数清洗、兜底改写或未透传校验。",
                "suggestion": "取消网关层的静默参数丢弃/改写逻辑，确保与原厂校验契约逐项对齐。",
            }
        )

    if ttft_tpot.get("executed") and not ttft_tpot.get("all_passed"):
        bad_b = [b["id"] for b in ttft_tpot.get("buckets", []) if not b.get("passed")]
        tpot = ttft_tpot.get("tpot") or {}
        defects.append(
            {
                "severity": "P0",
                "category": "TTFT / TPOT 性能基线",
                "title": "TTFT 或 TPOT 超出供应商自测基线达标线",
                "detail": f"TTFT 不达标档位: {bad_b or '无'}；TPOT avg={tpot.get('avg_ms')}ms (≤33ms), P90={tpot.get('p90_ms')}ms (≤46ms)。",
                "suggestion": "排查推理引擎 Chunked Prefill、TP/DP 并行度、量化配置与跨地域网络链路延迟。",
            }
        )

    if cache_res.get("executed") and not cache_res.get("passed"):
        defects.append(
            {
                "severity": "P0",
                "category": "KV 前缀缓存有效性",
                "title": "70k Warm → 30s → Probe 前缀缓存未达标",
                "detail": cache_res.get("reason", "缓存命中率低于 85% 或未返回 cached_tokens"),
                "suggestion": "检查多副本负载均衡是否启用前缀哈希亲和路由（Prefix-Aware Routing）、KV Cache 容量及 TTL 配置。",
            }
        )

    # Add remaining failed must-pass cases (excluding silent_ignores already grouped)
    silent_ids = {c["case_id"] for c in silent_ignores}
    for c in cases:
        if c.get("status") == "failed" and c.get("case_id") not in silent_ids and c.get("case_id") != "D2-18":
            defects.append(
                {
                    "severity": "P1" if c.get("level") == "必过" else "P2",
                    "category": f"{c.get('protocol')}/{c.get('dimension')}",
                    "title": f"[{c.get('case_id')}] {c.get('name')}",
                    "detail": c.get("diagnosis", "执行失败"),
                    "suggestion": "对照原厂协议契约与下方脱敏复现样本定位修复。",
                }
            )
        elif c.get("status") == "observed":
            defects.append(
                {
                    "severity": "P2",
                    "category": f"观察项/{c.get('dimension')}",
                    "title": f"[{c.get('case_id')}] {c.get('name')}",
                    "detail": c.get("diagnosis", "观察记录"),
                    "suggestion": "按需确认是否符合预期契约或已知差异项。",
                }
            )

    # Stress roofline warning
    if stress_res.get("executed"):
        knee = (stress_res.get("roofline") or {}).get("knee_concurrency")
        if knee is not None:
            defects.append(
                {
                    "severity": "P1",
                    "category": "并发屋顶与限流边界",
                    "title": f"并发压测在 c={knee} 出现 SLA 利用率/成功率拐点",
                    "detail": f"最佳 SLA 有效吞吐并发为 c={(stress_res.get('roofline') or {}).get('optimal_concurrency')}，峰值 Goodput={(stress_res.get('roofline') or {}).get('peak_sla_goodput_tps')} tok/s。",
                    "suggestion": "评估网关 RPM/TPM 限流阈值、推理队列并发上限及弹性扩容策略。",
                }
            )

    p0_cnt = sum(1 for d in defects if d["severity"] == "P0")
    p1_cnt = sum(1 for d in defects if d["severity"] == "P1")
    p2_cnt = sum(1 for d in defects if d["severity"] == "P2")

    return {
        "requested_model": requested_model,
        "observed_model_echoes": dict(echoes),
        "model_echo_consistent": len(mismatched_echoes) == 0 and len(echoes) > 0,
        "permanent_thinking_verified": thinking_verified,
        "permanent_thinking_status": thinking_status,
        "silent_param_ignore_count": len(silent_ignores),
        "cache_authenticity": (
            "已验证有效"
            if cache_res.get("passed")
            else ("未达标/疑似失效" if cache_res.get("executed") else "未执行")
        ),
        "defect_counts": {"P0": p0_cnt, "P1": p1_cnt, "P2": p2_cnt},
        "defects": defects,
        "known_differences": KNOWN_DIFFERENCES,
    }


def evaluate_run(run_data: Dict[str, Any]) -> Dict[str, Any]:
    """Produce complete evaluation block attached to run_data['evaluation']."""
    protocols = run_data.get("protocols") or {}
    cases = run_data.get("cases") or []
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    stress_res = run_data.get("stress") or {}
    req_model = (run_data.get("meta") or {}).get("model", "kimi-k3.1-pro")
    arxiv_score = (run_data.get("meta") or {}).get("arxivmath_score")

    checklist = evaluate_checklist_4(protocols, cases, ttft_tpot, cache_res)
    compat_14 = evaluate_compat_14(cases, protocols)
    arxiv = evaluate_arxivmath(arxiv_score)
    doc2_dims = evaluate_dimensions(cases, doc2_only=True)
    all_dims = evaluate_dimensions(cases, doc2_only=False)
    profile = build_defect_and_boundary_profile(req_model, cases, ttft_tpot, cache_res, stress_res, protocols)

    # Counts separated strictly (never conflate suite definition count with executed/passed)
    doc2_cases = [c for c in cases if c.get("source") == "doc2"]
    ext_cases = [c for c in cases if c.get("source") != "doc2"]
    doc1_core_cases = [c for c in cases if c.get("doc1_core")] or list(cases)

    plan = (run_data.get("meta") or {}).get("execution_plan") or {}
    plan_mods = plan.get("modules") or {}
    if "retest92" in plan_mods:
        retest92_executed = bool(plan_mods["retest92"])
    else:
        retest92_executed = len(doc2_cases) >= 92
    stress_executed = bool(stress_res.get("executed"))
    yuanji_executed = bool((run_data.get("yuanji_benchmark") or {}).get("available"))

    disabled_extended_modules: List[Dict[str, str]] = []
    if not retest92_executed:
        disabled_extended_modules.append(
            {
                "key": "retest92",
                "name": "Doc 2 完整 92 项缺陷复测",
                "enable_flag": "--with-retest92 或 --all",
            }
        )
    if not stress_executed:
        disabled_extended_modules.append(
            {
                "key": "stress",
                "name": "阶梯并发 SLA 压测",
                "enable_flag": "--with-stress（默认 c=1,4,8）或 --all",
            }
        )
    if not yuanji_executed:
        disabled_extended_modules.append(
            {
                "key": "yuanji",
                "name": "yuanji-sla-benchmark 联合压测",
                "enable_flag": "--yuanji-run 或 --yuanji-summary <path>",
            }
        )

    def _counts(lst: List[Dict[str, Any]]) -> Dict[str, int]:
        return {
            "defined": len(lst),
            "executed": sum(1 for c in lst if c.get("status") != "skipped"),
            "passed": sum(1 for c in lst if c.get("status") == "passed"),
            "failed": sum(1 for c in lst if c.get("status") == "failed"),
            "observed": sum(1 for c in lst if c.get("status") == "observed"),
            "skipped": sum(1 for c in lst if c.get("status") == "skipped"),
            "blocked": sum(1 for c in lst if c.get("status") == "blocked"),
        }

    checklist_all_pass = all(x["status"] == "PASS" for x in checklist)
    checklist_any_fail = any(x["status"] in ("FAIL", "BLOCKED") for x in checklist)
    p0_count = profile["defect_counts"]["P0"]

    # Optional Part 2 extended modules being disabled NEVER fail overall_verdict!
    if checklist_all_pass and p0_count == 0 and arxiv["status"] == "PASS":
        overall_verdict = "PASS"
        overall_label = (
            "准出通过（文档一基线全达标）"
            if (not retest92_executed and not stress_executed)
            else "准出通过（基线与扩展核验全达标）"
        )
    elif checklist_all_pass and p0_count == 0 and arxiv["status"] == "NOT_RUN":
        overall_verdict = "CONDITIONAL_PASS"
        overall_label = "条件通过（4 项文档一自测关口全过；缺 arxivmath 效果分证据）"
    elif checklist_any_fail or p0_count > 0:
        overall_verdict = "FAIL"
        overall_label = f"不通过（存在 {p0_count} 项 P0 阻断缺陷或基线关口未达标）"
    else:
        overall_verdict = "INCOMPLETE"
        overall_label = "证据不完整（存在未执行基线关口，按规范不计入通过）"

    # Collect request ID locations map across all cases
    req_id_locs = Counter()
    for c in cases:
        for rid in c.get("request_ids") or []:
            req_id_locs[rid.get("location", "unknown")] += 1

    compat_14_covered = sum(1 for g in compat_14 if g["executed"] > 0)

    return {
        "overall_verdict": overall_verdict,
        "overall_label": overall_label,
        "checklist_4": checklist,
        "compat_14": compat_14,
        "compat_14_covered": compat_14_covered,
        "arxivmath": arxiv,
        "counts_all": _counts(cases),
        "counts_doc1_core": _counts(doc1_core_cases),
        "counts_doc2": _counts(doc2_cases),
        "counts_ext": _counts(ext_cases),
        "retest92_executed": retest92_executed,
        "stress_executed": stress_executed,
        "yuanji_executed": yuanji_executed,
        "disabled_extended_modules": disabled_extended_modules,
        "dimensions_doc2": doc2_dims,
        "dimensions_all": all_dims,
        "defect_profile": profile,
        "request_id_locations": dict(req_id_locs),
    }
