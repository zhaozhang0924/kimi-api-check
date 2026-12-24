"""1-to-1 Report Generator matching 《Kimi-K3.1-Pro 供应商自测基线标准》 (MD / HTML / PDF).

报告排布顺序（开头 Checklist → 逐项验证结果 → 每一项验证明细）：
  - 报告头、元信息与关键异常提示（如账户余额/资金不足导致评测中断等）
  - 开头：自测 Checklist（4 项准出关口 + arxivmath 效果必跑关口）
  - 逐项验证结果（严格一一对应标准文档 一～五 章）：
      一、效果要求（arxivmath，含子集与资金不足情况说明）
      二、功能兼容性要求（#1 ~ #14 逐项结果总表 + 版本差异与验收判定）
      三、TTFT 基线（按输入长度 5 档对照表 + 内联 SVG 图表）
      四、TPOT 基线（avg / P50 / P90 对照表 + 内联 SVG 图表）
      五、缓存基线（命中率 + TTL + 四步缓存测试方法对照）
  - 最后：逐项检查详情（与上述每一项完全一一对应）：
      7.1 一、效果要求（arxivmath）验证明细
      7.2 二、功能兼容性要求（#1 ~ #14）逐项验证明细
      7.3 三 & 四、TTFT / TPOT 分档与逐样本验证明细
      7.4 五、缓存基线（Warm → 30s → Probe）验证明细
      7.5 可观测性、客户端环境与脱敏声明
"""

from __future__ import annotations

import html as html_lib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _esc(val: Any) -> str:
    return html_lib.escape("" if val is None else str(val), quote=True)


def _fmt_ms(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{val:.1f} ms" if val < 1000 else f"{val:,.0f} ms"


def _fmt_req_ids(rids: Any) -> str:
    if not rids:
        return "—"
    parts = []
    for r in rids[:2]:
        if isinstance(r, dict):
            loc = r.get("location") or ""
            val = r.get("value") or ""
            parts.append(f"{loc}:{val}" if loc else str(val))
        else:
            parts.append(str(r))
    return ", ".join(parts) or "—"


def _badge_html(status: str, label: Optional[str] = None) -> str:
    s = (status or "").upper()
    txt = label or status or "—"
    if s in ("PASS", "PASSED", "达标", "对齐", "AVAILABLE"):
        cls = "b-pass"
    elif s in ("FAIL", "FAILED", "不达标", "存在偏差", "不一致", "ERROR"):
        cls = "b-fail"
    elif s in ("OBSERVED", "CONDITIONAL_PASS", "基本对齐(含观察项)", "部分验证(观察)", "需独立1h证据", "达标(功能可用)"):
        cls = "b-obs"
    elif s in ("BLOCKED", "受阻"):
        cls = "b-blk"
    else:
        cls = "b-skip"
    return f'<span class="badge {cls}">{_esc(txt)}</span>'


def _svg_ttft_bar_chart(buckets: List[Dict[str, Any]]) -> str:
    executed = [b for b in buckets if b.get("executed")]
    if not executed:
        return '<div class="empty-box">未执行 TTFT 分档冷请求测试</div>'
    w, h = 760, 272
    pad_l, pad_r, pad_t, pad_b = 64, 24, 40, 48
    cw, ch = w - pad_l - pad_r, h - pad_t - pad_b
    max_v = max(
        max(b.get("official_avg_ms") or 0, b.get("pass_avg_ms") or 0, b.get("actual_avg_ms") or 0, b.get("actual_p90_ms") or 0)
        for b in executed
    )
    max_v = max(max_v * 1.18, 1000.0)
    n = len(executed)
    group_w = cw / max(n, 1)
    bar_gap = 3.0 if n >= 5 else 4.0
    bar_w = min(22.0, group_w * 0.19) if n >= 5 else min(28.0, group_w * 0.22)
    val_fs = 8.0 if n >= 5 else 9.0

    col_off = "#94a3b8"
    col_lim = "#cbd5e1"
    col_avg_pass = "#10b981"
    col_avg_fail = "#f97316"
    col_p90_pass = "#2563eb"
    col_p90_fail = "#dc2626"

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">']
    parts.append('<rect width="100%" height="100%" fill="#ffffff" rx="8"/>')
    for i in range(5):
        yv = max_v * i / 4.0
        y = pad_t + ch - ch * (yv / max_v)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{yv:.0f}</text>')
    parts.append(f'<text x="{pad_l - 8}" y="{pad_t - 10}" text-anchor="end" font-size="9.5" fill="#94a3b8">ms</text>')

    for idx, b in enumerate(executed):
        gx = pad_l + idx * group_w + group_w / 2.0
        vals = [
            (b.get("official_avg_ms") or 0, col_off),
            (b.get("pass_avg_ms") or 0, col_lim),
            (b.get("actual_avg_ms") or 0, col_avg_pass if b.get("pass_avg") else col_avg_fail),
            (b.get("actual_p90_ms") or 0, col_p90_pass if b.get("pass_p90") else col_p90_fail),
        ]
        start_x = gx - (len(vals) * bar_w + (len(vals) - 1) * bar_gap) / 2.0
        for j, (v, color) in enumerate(vals):
            bx = start_x + j * (bar_w + bar_gap)
            bh = ch * (v / max_v)
            by = pad_t + ch - bh
            parts.append(
                f'<rect data-bar="ttft" x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{max(bh, 1):.1f}" fill="{color}" rx="3"/>'
            )
            if v > 0:
                parts.append(f'<text x="{bx + bar_w / 2:.1f}" y="{by - 4:.1f}" text-anchor="middle" font-size="{val_fs}" fill="#334155">{v:.0f}</text>')
        parts.append(f'<text x="{gx:.1f}" y="{h - 18}" text-anchor="middle" font-size="11" font-weight="600" fill="#1e293b">{_esc(b["label"])}</text>')

    avg_has_pass = any(bool(b.get("pass_avg")) for b in executed)
    avg_has_fail = any(not bool(b.get("pass_avg")) for b in executed)
    p90_has_pass = any(bool(b.get("pass_p90")) for b in executed)
    p90_has_fail = any(not bool(b.get("pass_p90")) for b in executed)

    legends: List[Tuple[str, str]] = [("原厂 avg", col_off), ("达标上限 avg", col_lim)]
    if avg_has_pass and avg_has_fail:
        legends.append(("实测 avg(达标)", col_avg_pass))
        legends.append(("实测 avg(超标)", col_avg_fail))
    elif avg_has_pass:
        legends.append(("实测 avg (达标)", col_avg_pass))
    else:
        legends.append(("实测 avg (超标)", col_avg_fail))

    if p90_has_pass and p90_has_fail:
        legends.append(("实测 P90(达标)", col_p90_pass))
        legends.append(("实测 P90(超标)", col_p90_fail))
    elif p90_has_pass:
        legends.append(("实测 P90 (达标)", col_p90_pass))
    else:
        legends.append(("实测 P90 (超标)", col_p90_fail))

    lx = float(pad_l)
    for lbl, col in legends:
        parts.append(f'<rect data-legend="ttft" x="{lx:.1f}" y="11" width="10" height="10" fill="{col}" rx="2"/>')
        parts.append(f'<text x="{lx + 14:.1f}" y="20" font-size="10.5" fill="#475569">{lbl}</text>')
        est_w = 14.0 + sum(10.5 if ord(ch) > 127 else 6.2 for ch in lbl) + 18.0
        lx += est_w
    parts.append("</svg>")
    return "".join(parts)


def _svg_tpot_bar_chart(tpot: Dict[str, Any]) -> str:
    if not tpot.get("executed"):
        return '<div class="empty-box">未执行 TPOT 采样</div>'
    metrics = [
        ("TPOT avg", tpot.get("official_avg_ms", 25), tpot.get("pass_avg_ms", 33), tpot.get("avg_ms") or 0, tpot.get("pass_avg")),
        ("TPOT P50", tpot.get("official_p50_ms", 29), tpot.get("pass_p50_ms", 38), tpot.get("p50_ms") or 0, tpot.get("pass_p50")),
        ("TPOT P90", tpot.get("official_p90_ms", 35), tpot.get("pass_p90_ms", 46), tpot.get("p90_ms") or 0, tpot.get("pass_p90")),
    ]
    w, h = 760, 192
    pad_l, pad_r, pad_t, pad_b = 92, 54, 34, 22
    cw = w - pad_l - pad_r
    max_v = max(max(m[1], m[2], m[3]) for m in metrics) * 1.25
    row_h = (h - pad_t - pad_b) / len(metrics)

    col_pass = "#10b981"
    col_fail = "#ef4444"

    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">']
    parts.append('<rect width="100%" height="100%" fill="#ffffff" rx="8"/>')
    for idx, (name, off_v, lim_v, act_v, ok) in enumerate(metrics):
        cy = pad_t + idx * row_h + row_h * 0.5
        parts.append(f'<text x="{pad_l - 10}" y="{cy + 4:.1f}" text-anchor="end" font-size="11.5" font-weight="600" fill="#1e293b">{name}</text>')
        lim_w = cw * (lim_v / max_v)
        parts.append(f'<rect x="{pad_l}" y="{cy - 12:.1f}" width="{lim_w:.1f}" height="24" fill="#f1f5f9" stroke="#cbd5e1" rx="4"/>')
        off_x = pad_l + cw * (off_v / max_v)
        parts.append(f'<line x1="{off_x:.1f}" y1="{cy - 15:.1f}" x2="{off_x:.1f}" y2="{cy + 15:.1f}" stroke="#64748b" stroke-width="1.5" stroke-dasharray="3,2"/>')
        act_w = cw * (act_v / max_v)
        col = col_pass if ok else col_fail
        parts.append(f'<rect data-bar="tpot" x="{pad_l}" y="{cy - 8:.1f}" width="{max(act_w, 2):.1f}" height="16" fill="{col}" rx="3"/>')
        parts.append(f'<text x="{pad_l + max(act_w, lim_w) + 8:.1f}" y="{cy + 4:.1f}" font-size="10.5" font-weight="600" fill="#334155">{act_v:.1f}ms (≤{lim_v:.0f}ms)</text>')

    lx = float(pad_l)
    parts.append(f'<line x1="{lx:.1f}" y1="15" x2="{lx + 14:.1f}" y2="15" stroke="#64748b" stroke-width="1.5" stroke-dasharray="3,2"/>')
    parts.append(f'<text x="{lx + 18:.1f}" y="19" font-size="10.5" fill="#475569">原厂基线</text>')
    lx += 78.0
    parts.append(f'<rect x="{lx:.1f}" y="10" width="10" height="10" fill="#f1f5f9" stroke="#cbd5e1" rx="2"/>')
    parts.append(f'<text x="{lx + 14:.1f}" y="19" font-size="10.5" fill="#475569">达标上限 (≤×1.3)</text>')
    lx += 116.0
    has_pass = any(bool(m[4]) for m in metrics)
    has_fail = any(not bool(m[4]) for m in metrics)
    tpot_legends: List[Tuple[str, str]] = []
    if has_pass:
        tpot_legends.append(("实测 TPOT (达标)", col_pass))
    if has_fail:
        tpot_legends.append(("实测 TPOT (超标)", col_fail))
    for lbl, col in tpot_legends:
        parts.append(f'<rect data-legend="tpot" x="{lx:.1f}" y="10" width="10" height="10" fill="{col}" rx="2"/>')
        parts.append(f'<text x="{lx + 14:.1f}" y="19" font-size="10.5" fill="#475569">{lbl}</text>')
        lx += 14.0 + sum(10.5 if ord(ch) > 127 else 6.2 for ch in lbl) + 16.0
    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Markdown Renderer (Checklist First -> Results 一~五 -> Detailed Verification Records)
# ---------------------------------------------------------------------------

def render_markdown(run_data: Dict[str, Any]) -> str:
    meta = run_data.get("meta") or {}
    ev = run_data.get("evaluation") or {}
    protocols = run_data.get("protocols") or {}
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    monitor = run_data.get("host_monitor") or {}
    cases = run_data.get("cases") or []
    cases_by_grp: Dict[str, List[Dict[str, Any]]] = {}
    for c in cases:
        cases_by_grp.setdefault(c.get("compat_group", ""), []).append(c)

    arx = ev.get("arxivmath") or {}
    ad = arx.get("detail") or {}
    compat_14 = ev.get("compat_14") or []
    ttft_5 = ev.get("ttft_5_buckets") or []
    tpot = ttft_tpot.get("tpot") or {}
    checklist = ev.get("checklist_4") or []
    cnt = ev.get("counts") or {}
    special_notes = meta.get("special_notes") or []

    md: List[str] = []
    md.append("# Kimi-K3.1-Pro 供应商自测基线验收报告")
    md.append("")
    md.append("> 本报告严格对标《Kimi-K3.1-Pro 供应商自测基线标准》，结构为：**自测 Checklist（置顶） → 逐项验证结果（一～五章） → 每一项验证明细（第七章）**。")
    md.append("")
    md.append("## 基本信息与总览")
    md.append("")
    md.append(f"- **总体结论**：`{ev.get('overall_verdict')}` — {ev.get('overall_label')}")
    md.append(f"- **测试对象（脱敏 Base URL）**：`{meta.get('base_url_masked')}`")
    md.append(f"- **原厂模型别名 / 实际回显标识**：`{meta.get('model')}` / `{ev.get('model_echoes') or '—'}`")
    md.append(
        f"- **实际验证路径**：Chat=`{(protocols.get('chat') or {}).get('path')}` (`{(protocols.get('chat') or {}).get('status')}`) ｜ "
        f"Responses=`{(protocols.get('responses') or {}).get('path')}` (`{(protocols.get('responses') or {}).get('status')}`) ｜ "
        f"Messages=`{(protocols.get('messages') or {}).get('path')}` (`{(protocols.get('messages') or {}).get('status')}`)"
    )
    md.append(f"- **采集时间 / 验证模式**：`{meta.get('started_at')}` ~ `{meta.get('finished_at')}` · `{meta.get('tier')}`")
    md.append(
        f"- **兼容性用例统计**：共定义 `{cnt.get('defined', 0)}` 项，已执行 `{cnt.get('executed', 0)}` 项"
        f"（通过 `{cnt.get('passed', 0)}` · 失败 `{cnt.get('failed', 0)}` · 观察 `{cnt.get('observed', 0)}` · 跳过 `{cnt.get('skipped', 0)}` · 阻塞 `{cnt.get('blocked', 0)}`）"
    )
    for note in special_notes:
        md.append(f"- **⚠ 重要说明**：{note}")
    md.append("")

    # === 开头：自测 Checklist ===
    md.append("---")
    md.append("## 六、自测 Checklist（准出总览）")
    md.append("")
    md.append("| # | 检查项 | 通过标准 | 自测结果 | 实测依据 |")
    md.append("|---|---|---|:---:|---|")
    for item in checklist:
        chk = "[✓] 通过" if item["status"] == "PASS" else ("[✗] 未通过" if item["status"] in ("FAIL", "BLOCKED") else "[ ] 未执行")
        md.append(f"| {item['id']} | {item['name']} | {item['standard']} | **{chk}** | {item['detail']} |")
    arx_chk = "[✓] 通过" if arx.get("status") == "PASS" else ("[✗] 未通过" if arx.get("status") == "FAIL" else "[ ] 未执行")
    md.append(f"| 效果必跑 | arxivmath 数据集效果基线 | 原厂分数 64.7959，分数差异 ≤ 5%（≥ 61.5561） | **{arx_chk}** | {arx.get('reason', '未执行')} |")
    md.append("")

    # === 一、效果要求 ===
    md.append("---")
    md.append("## 一、效果要求")
    md.append("")
    arx_score_s = f"{arx['score']:.4f}" if arx.get("score") is not None else "未执行"
    arx_diff_s = f"{arx['diff_pct']:+.2f}%" if arx.get("diff_pct") is not None else "—"
    md.append("| 评测集 | 原厂分数 | 必跑 | 达标线（差异≤5%） | 实测分数 | 差异 | 有效/跳过题数 | 结论 | 链接 |")
    md.append("|---|---:|:---:|---:|---:|---:|:---:|:---:|---|")
    samples_s = (
        f"{ad.get('num_samples', '—')} / 跳过 {ad.get('skipped_count', 0)}"
        if arx.get("executed")
        else "—"
    )
    md.append(
        f"| `{arx.get('dataset', 'arxivmath')}` | {arx.get('official_score', 64.7959)} | yes | ≥ {arx.get('min_pass_score', 61.5561)} | "
        f"**{arx_score_s}** | {arx_diff_s} | {samples_s} | **{arx.get('verdict_label', '未执行')}** | {arx.get('url', 'https://matharena.ai/arxivmath/')} |"
    )
    md.append("")
    md.append(f"- **判定说明**：{arx.get('reason', '—')}")
    if ad.get("analysis_note"):
        md.append(f"- **截断与断流原因说明**：{ad['analysis_note']}")
    if ad.get("quota_note"):
        md.append(f"- **⚠ 资金不足说明**：{ad['quota_note']}")
    md.append("")

    # === 二、功能兼容性要求（#1 ~ #14）===
    md.append("---")
    md.append("## 二、功能兼容性要求（#1 ~ #14 逐项验证结果）")
    md.append("")
    md.append("| # | 检查项 | 功能达标结论 | 兼容性对齐结论 | Chat | Responses | Messages | 检查摘要 |")
    md.append("|---|---|---|---|:---:|:---:|:---:|---|")
    for g in compat_14:
        pc = g.get("protocol_coverage") or {}
        md.append(
            f"| {g['id']} | {g['name']} | **{g['functional_verdict']}** | **{g['compatibility_verdict']}** | "
            f"{pc.get('chat', '—')} | {pc.get('responses', '—')} | {pc.get('messages', '—')} | {g['note']} |"
        )
    md.append("")
    md.append("### 版本差异与验收判定")
    md.append("")
    for kd in ev.get("known_differences") or []:
        md.append(f"- **`{kd['id']}` ({kd['protocol']} · `{kd['scope']}`)**：{kd['description']}")
    md.append("- **判定原则**：功能达标与兼容性分别给结论；缺证据不算通过；通过、失败、观察、跳过、阻塞分开统计。")
    md.append("")

    # === 三、TTFT 基线 ===
    md.append("---")
    md.append("## 三、TTFT 基线（按输入长度分档）")
    md.append("")
    md.append(
        f"> 测试条件：`stream=true`，`max_tokens=256`，无缓存命中（冷请求）。当前模式：`{ttft_tpot.get('mode', 'skip')}`，"
        f"每档样本数：`{ttft_tpot.get('samples_per_bucket', 0)}`。"
    )
    md.append("")
    md.append("| 输入长度区间 | 原厂基线 avg | 达标线 avg (≤×1.3) | 实测 avg | avg 偏差 | 原厂基线 P90 | 达标线 P90 (≤×1.5) | 实测 P90 | 样本(成功/请求) | 结论 |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|:---:|")
    for b in ttft_5:
        if b.get("executed"):
            diff_s = f"{b['avg_vs_official_pct']:+.1f}%" if b.get("avg_vs_official_pct") is not None else "—"
            md.append(
                f"| {b['label']} | {b['official_avg_ms']:.0f} ms | ≤ {b['pass_avg_ms']:.0f} ms | {_fmt_ms(b.get('actual_avg_ms'))} | {diff_s} | "
                f"{b['official_p90_ms']:.0f} ms | ≤ {b['pass_p90_ms']:.0f} ms | {_fmt_ms(b.get('actual_p90_ms'))} | "
                f"{b['samples_succeeded']}/{b['samples_requested']} | **{b['status']}** |"
            )
        else:
            md.append(
                f"| {b['label']} | {b['official_avg_ms']:.0f} ms | ≤ {b['pass_avg_ms']:.0f} ms | — | — | "
                f"{b['official_p90_ms']:.0f} ms | ≤ {b['pass_p90_ms']:.0f} ms | — | 0/0 | **未执行** |"
            )
    md.append("")

    # === 四、TPOT 基线 ===
    md.append("---")
    md.append("## 四、TPOT 基线")
    md.append("")
    md.append("| 指标 | 原厂基线值 | 达标线 (≤基线×1.3) | 实测值 | 结论 |")
    md.append("|---|---:|---:|---:|:---:|")
    if tpot.get("executed"):
        md.append(f"| TPOT avg | 25 ms | ≤ 33 ms | {_fmt_ms(tpot.get('avg_ms'))} | **{'PASS' if tpot.get('pass_avg') else 'FAIL'}** |")
        md.append(f"| TPOT P50 | 29 ms | ≤ 38 ms | {_fmt_ms(tpot.get('p50_ms'))} | **{'PASS' if tpot.get('pass_p50') else 'FAIL'}** |")
        md.append(f"| TPOT P90 | 35 ms | ≤ 46 ms | {_fmt_ms(tpot.get('p90_ms'))} | **{'PASS' if tpot.get('pass_p90') else 'FAIL'}** |")
    else:
        md.append("| TPOT avg | 25 ms | ≤ 33 ms | — | **未执行** |")
        md.append("| TPOT P50 | 29 ms | ≤ 38 ms | — | **未执行** |")
        md.append("| TPOT P90 | 35 ms | ≤ 46 ms | — | **未执行** |")
    md.append("")

    # === 五、缓存基线 ===
    md.append("---")
    md.append("## 五、缓存基线")
    md.append("")
    md.append("| 指标 | 原厂基线值 | 达标线 | 实测值 | 结论 | 测试方法 |")
    md.append("|---|---|---|---|:---:|---|")
    if cache_res.get("executed"):
        hr = f"{cache_res['hit_rate_pct']}%" if cache_res.get("hit_rate_pct") is not None else "缺失"
        hr_ok = "PASS" if (cache_res.get("hit_pass") and cache_res.get("checklist_diff_pass")) else "FAIL"
        ttl_v = f"{cache_res.get('wait_seconds')}s 后仍命中" if cache_res.get("ttl_ok") else f"{cache_res.get('wait_seconds')}s 后未达标"
        ttl_ok = "PASS" if cache_res.get("ttl_ok") else "FAIL"
    else:
        hr, hr_ok, ttl_v, ttl_ok = "未执行", "未执行", "未执行", "未执行"
    md.append(f"| 缓存命中率（90%前缀重复） | 89.4% | ≥ 85%（Checklist 差≤5%） | {hr} | **{hr_ok}** | 发相同前缀 prompt，第二次请求检查 `cached_tokens` |")
    md.append(f"| TTL（缓存存活时长） | ~50s（1min 起失效） | ≥ 30s | {ttl_v} | **{ttl_ok}** | warm 后间隔 30s 再次请求，检查仍命中 |")
    md.append("")
    if cache_res.get("executed"):
        md.append(f"- **四步法实测核验**：{cache_res.get('reason')}")
    else:
        md.append("> 未执行 70k Warm → 30s → Probe 缓存验证（缺证据不算通过）。")
    md.append("")

    # === 七、逐项检查详情 ===
    md.append("---")
    md.append("## 七、逐项检查详情")
    md.append("")

    md.append("### 7.1 一、效果要求（`arxivmath`）验证明细")
    md.append("")
    if arx.get("executed"):
        md.append(f"- **评测方式**：`yuanji-bench eval bench arxivmath`（`{ad.get('source_file', 'manual')}`）")
        md.append(f"- **实测分数**：`{arx.get('score')}`（原始值 `{ad.get('raw_score', arx.get('score'))}`）｜ **原厂基线**：`64.7959` ｜ **差异**：`{arx.get('diff_pct'):+.2f}%`")
        if ad.get("num_samples") is not None:
            md.append(f"- **有效样本数**：`{ad.get('num_samples')}` 题 ｜ **容错跳过**：`{ad.get('skipped_count', 0)}` 题 ｜ **耗时**：`{ad.get('elapsed_seconds', '—')}s`")
        if ad.get("quota_note"):
            md.append(f"- **资金不足详细说明**：{ad['quota_note']}")
        if ad.get("subsets"):
            md.append("")
            md.append("| 子集 | 有效题数 | 得分 (%) |")
            md.append("|---|---:|---:|")
            for sub in ad["subsets"]:
                md.append(f"| `{sub['name']}` | {sub.get('num', '—')} | {sub.get('score', '—')}% |")
        ps = ad.get("perf_summary") or {}
        if ps:
            usg = ps.get("usage") or {}
            ot = usg.get("output_tokens") or {}
            tt = ps.get("ttft") or {}
            tp = ps.get("tpot") or {}
            md.append("")
            md.append(
                f"- **评测期间推理画像**：总消耗 `{usg.get('total_tokens_count', '—'):,}` tokens"
                f"（输入 `{usg.get('total_input_tokens', '—'):,}`，输出 `{usg.get('total_output_tokens', '—'):,}`），"
                f"单题输出均值 `{ot.get('mean', '—')}` / P50 `{ot.get('50%', '—')}` / P75 `{ot.get('75%', '—')}` / Max `{ot.get('max', '—')}` tokens；"
                f"TTFT 均值 `{tt.get('mean', '—')}s`，TPOT 均值 `{round(tp['mean']*1000, 2) if isinstance(tp.get('mean'), (int, float)) else '—'} ms`。"
            )
    else:
        md.append(f"- {arx.get('reason', '未执行')}")
    md.append("")

    md.append("### 7.2 二、功能兼容性要求（#1 ~ #14）逐项验证明细")
    md.append("")
    for g in compat_14:
        g_cases = cases_by_grp.get(g["key"], [])
        md.append(f"#### #{g['id']} {g['name']}")
        md.append("")
        md.append(f"- **验收要求**：{g['requirement']}")
        md.append(f"- **判定结论**：功能=`{g['functional_verdict']}` ｜ 兼容性=`{g['compatibility_verdict']}` ｜ {g['note']}")
        md.append("")
        if g_cases:
            md.append("| 用例 ID | 协议 | 检查内容 | 等级 | 结果 | HTTP | E2E | TTFT | In/Out Tok | Request ID | 详细诊断 |")
            md.append("|---|---|---|:---:|:---:|---:|---:|---:|---|---|---|")
            for c in g_cases:
                tok_s = f"{c.get('prompt_tokens') if c.get('prompt_tokens') is not None else '—'}/{c.get('output_tokens') if c.get('output_tokens') is not None else '—'}"
                diag_s = str(c.get("diagnosis") or "").replace("|", "/").replace("\n", " ")
                md.append(
                    f"| `{c['case_id']}` | {c['protocol']} | {c['name']} | {c['level']} | **{c['status']}** | "
                    f"{c.get('http_status') or '—'} | {_fmt_ms(c.get('e2e_ms'))} | {_fmt_ms(c.get('ttft_ms'))} | "
                    f"{tok_s} | `{_fmt_req_ids(c.get('request_ids'))}` | {diag_s} |"
                )
            bad_items = [c for c in g_cases if c.get("status") in ("failed", "blocked") and c.get("response_excerpt")]
            if bad_items:
                md.append("")
                for bc in bad_items:
                    md.append(f"  - 脱敏响应摘录 (`{bc['case_id']}`): `{str(bc['response_excerpt']).replace(chr(10), ' ')[:260]}`")
        else:
            md.append("> 本次模式未执行该项用例。")
        md.append("")

    md.append("### 7.3 三 & 四、TTFT / TPOT 分档与逐样本验证明细")
    md.append("")
    exec_buckets = [b for b in ttft_5 if b.get("executed")]
    if exec_buckets:
        md.append("| 分档 | 目标 Token | 实测均输入 | 实测均输出 | 成功/请求 | avg TTFT | P50 TTFT | P90 TTFT | avg E2E | avg TPOT | 意外缓存命中 | 结论 |")
        md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|")
        for b in exec_buckets:
            md.append(
                f"| {b['label']} | ~{b.get('nominal_target_tokens', '—')} | {b.get('avg_prompt_tokens') or '—'} | {b.get('avg_output_tokens') or '—'} | "
                f"{b['samples_succeeded']}/{b['samples_requested']} | {_fmt_ms(b.get('actual_avg_ms'))} | {_fmt_ms(b.get('actual_p50_ms'))} | "
                f"{_fmt_ms(b.get('actual_p90_ms'))} | {_fmt_ms(b.get('actual_avg_e2e_ms'))} | {_fmt_ms(b.get('actual_avg_tpot_ms'))} | "
                f"{b.get('unexpected_cache_hits', 0)} | **{b['status']}** |"
            )
        md.append("")
        for b in exec_buckets:
            samples = b.get("samples") or []
            if samples:
                md.append(f"#### 分档 `{b['label']}` 逐样本明细")
                md.append("")
                md.append("| # | HTTP | Prompt Tok | Out Tok | Cached Tok | TTFT | TPOT | E2E | Request ID | 状态/错误 |")
                md.append("|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
                for s in samples:
                    st_s = "OK" if s.get("ok") else str(s.get("error") or "FAIL").replace("|", "/")
                    md.append(
                        f"| {s['index']} | {s.get('http_status') or '—'} | {s.get('prompt_tokens') if s.get('prompt_tokens') is not None else '—'} | "
                        f"{s.get('output_tokens') if s.get('output_tokens') is not None else '—'} | {s.get('cached_tokens') if s.get('cached_tokens') is not None else '—'} | "
                        f"{_fmt_ms(s.get('ttft_ms'))} | {_fmt_ms(s.get('tpot_ms'))} | {_fmt_ms(s.get('e2e_ms'))} | "
                        f"`{_fmt_req_ids(s.get('request_ids'))}` | {st_s} |"
                    )
                md.append("")
    else:
        md.append("> 本次未执行 TTFT/TPOT 采样。")
        md.append("")

    md.append("### 7.4 五、缓存基线（Warm → 30s → Probe）验证明细")
    md.append("")
    if cache_res.get("executed"):
        md.append("| 阶段 | HTTP | Prompt Tokens | Cache 读 / 写 | TTFT | E2E | Request ID |")
        md.append("|---|---:|---:|---:|---:|---:|---|")
        md.append(
            f"| 1. Warm (~70k) | {cache_res.get('warm_http') or '—'} | {cache_res.get('warm_prompt_tokens') or '—'} | "
            f"write={cache_res.get('warm_cache_write_tokens') if cache_res.get('warm_cache_write_tokens') is not None else '—'} | "
            f"{_fmt_ms(cache_res.get('warm_ttft_ms'))} | {_fmt_ms(cache_res.get('warm_e2e_ms'))} | `{_fmt_req_ids(cache_res.get('warm_request_ids'))}` |"
        )
        md.append(f"| 2. 等待 | — | — | 间隔 `{cache_res.get('wait_seconds')}s` | — | — | — |")
        md.append(
            f"| 3. Probe (byte-exact) | {cache_res.get('probe_http') or '—'} | {cache_res.get('probe_prompt_tokens') or '—'} | "
            f"read={cache_res.get('probe_cached_tokens') if cache_res.get('probe_cached_tokens') is not None else '—'} ({cache_res.get('hit_rate_pct')}%) | "
            f"{_fmt_ms(cache_res.get('probe_ttft_ms'))} | {_fmt_ms(cache_res.get('probe_e2e_ms'))} | `{_fmt_req_ids(cache_res.get('probe_request_ids'))}` |"
        )
        md.append("")
        md.append(f"- TTFT 加速比：`{cache_res.get('ttft_speedup_x') or '—'}x` ｜ 判定：`{'PASS' if cache_res.get('passed') else 'FAIL'}`")
    else:
        md.append("> 本次未执行缓存验证。")
    md.append("")

    md.append("### 7.5 可观测性、客户端环境与脱敏声明")
    md.append("")
    md.append(f"- **Request ID 采集位置分布**：`{ev.get('request_id_locations') or '未采集到'}`")
    mstats = monitor.get("stats") or {}
    if mstats:
        md.append(
            f"- **客户端资源观测**（{monitor.get('cpu_cores')} cores, 耗时 {monitor.get('duration_s')}s）："
            f"CPU 均值/峰值 `{mstats['cpu_pct']['avg']}% / {mstats['cpu_pct']['max']}%`，"
            f"内存均值/峰值 `{mstats['mem_pct']['avg']}% / {mstats['mem_pct']['max']}%`，"
            f"客户端瓶颈：`{'存在' if monitor.get('client_bottleneck_detected') else '无'}`"
        )
    md.append("- **脱敏声明**：报告已自动脱敏 API Key、Authorization/x-api-key 请求头及宿主机个人路径。")
    md.append("")
    return "\n".join(md)


# ---------------------------------------------------------------------------
# HTML Renderer (Checklist First -> Results 一~五 -> Detailed Verification Records)
# ---------------------------------------------------------------------------

def render_html(run_data: Dict[str, Any]) -> str:
    meta = run_data.get("meta") or {}
    ev = run_data.get("evaluation") or {}
    protocols = run_data.get("protocols") or {}
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    monitor = run_data.get("host_monitor") or {}
    cases = run_data.get("cases") or []
    cases_by_grp: Dict[str, List[Dict[str, Any]]] = {}
    for c in cases:
        cases_by_grp.setdefault(c.get("compat_group", ""), []).append(c)

    arx = ev.get("arxivmath") or {}
    ad = arx.get("detail") or {}
    compat_14 = ev.get("compat_14") or []
    ttft_5 = ev.get("ttft_5_buckets") or []
    tpot = ttft_tpot.get("tpot") or {}
    checklist = ev.get("checklist_4") or []
    cnt = ev.get("counts") or {}
    special_notes = meta.get("special_notes") or []

    # Top alert banner for quota shortage / special notes
    alert_items = list(special_notes)
    if ad.get("quota_note") and ad["quota_note"] not in alert_items:
        alert_items.append(ad["quota_note"])
    alert_html = ""
    if alert_items:
        li_html = "".join(f"<li>{_esc(x)}</li>" for x in alert_items)
        alert_html = f'<div class="note-box"><strong>测试环境与资金情况说明</strong><ul>{li_html}</ul></div>'

    # Checklist rows (placed FIRST right after header!)
    checklist_rows = []
    for item in checklist:
        chk_lbl = "☑ 通过" if item["status"] == "PASS" else ("☒ 未通过" if item["status"] in ("FAIL", "BLOCKED") else "☐ 未执行")
        anchor = {1: "#sec-compat", 2: "#sec-compat", 3: "#sec-ttft", 4: "#sec-cache"}.get(item["id"], "#sec-compat")
        checklist_rows.append(
            f"<tr><td class='tc'><strong>{item['id']}</strong></td>"
            f"<td><a href='{anchor}'><strong>{_esc(item['name'])}</strong></a></td>"
            f"<td>{_esc(item['standard'])}</td><td class='tc'>{_badge_html(item['status'], chk_lbl)}</td>"
            f"<td>{_esc(item['detail'])}</td></tr>"
        )
    arx_chk_lbl = "☑ 通过" if arx.get("status") == "PASS" else ("☒ 未通过" if arx.get("status") == "FAIL" else "☐ 未执行")
    arx_reason_short = arx.get("reason", "未执行") + ("（注：因账户资金不足仅完成 60/103 题，须充值复测）" if ad.get("quota_note") else "")
    checklist_rows.append(
        f"<tr><td class='tc'><strong>效果</strong></td>"
        f"<td><a href='#sec-arxivmath'><strong>arxivmath 效果必跑项</strong></a></td>"
        f"<td>原厂分数 64.7959，分数差异 ≤ 5%（≥ 61.5561）</td>"
        f"<td class='tc'>{_badge_html(arx.get('status', 'NOT_RUN'), arx_chk_lbl)}</td>"
        f"<td>{_esc(arx_reason_short)}</td></tr>"
    )

    # Section 一: arxivmath
    arx_score_s = f"{arx['score']:.4f}" if arx.get("score") is not None else "未执行"
    arx_diff_s = f"{arx['diff_pct']:+.2f}%" if arx.get("diff_pct") is not None else "—"
    arx_samples_s = f"{ad.get('num_samples', '—')} / 跳过 {ad.get('skipped_count', 0)}" if arx.get("executed") else "—"
    arx_analysis_html = (
        f'<p class="req-note"><strong>截断与断流原因说明：</strong>{_esc(ad["analysis_note"])}</p>'
        if ad.get("analysis_note")
        else ""
    )
    arx_quota_callout = (
        f'<div class="note-box" style="margin-top:10px"><strong>资金不足中断说明：</strong>{_esc(ad["quota_note"])}</div>'
        if ad.get("quota_note")
        else ""
    )

    # Section 二: compat 14 summary
    compat_rows = []
    for g in compat_14:
        pc = g.get("protocol_coverage") or {}
        compat_rows.append(
            f"<tr><td class='tc nw'><strong>{g['id']}</strong></td><td><a href='#detail-compat-{g['id']}'><strong>{_esc(g['name'])}</strong></a></td>"
            f"<td class='tc nw'>{_badge_html(g['functional_verdict'])}</td>"
            f"<td class='tc nw'>{_badge_html(g['compatibility_verdict'])}</td>"
            f"<td class='mono tc nw'>{_esc(pc.get('chat', '—'))}</td>"
            f"<td class='mono tc nw'>{_esc(pc.get('responses', '—'))}</td>"
            f"<td class='mono tc nw'>{_esc(pc.get('messages', '—'))}</td>"
            f"<td>{_esc(g['note'])}</td></tr>"
        )

    # Section 三: TTFT 5 buckets
    ttft_rows = []
    for b in ttft_5:
        if b.get("executed"):
            diff_s = f"{b['avg_vs_official_pct']:+.1f}%" if b.get("avg_vs_official_pct") is not None else "—"
            ttft_rows.append(
                f"<tr><td><strong>{_esc(b['label'])}</strong></td>"
                f"<td class='tr'>{b['official_avg_ms']:.0f} ms</td><td class='tr'>≤ {b['pass_avg_ms']:.0f} ms</td>"
                f"<td class='tr'><strong>{_fmt_ms(b.get('actual_avg_ms'))}</strong></td><td class='tr'>{diff_s}</td>"
                f"<td class='tr'>{b['official_p90_ms']:.0f} ms</td><td class='tr'>≤ {b['pass_p90_ms']:.0f} ms</td>"
                f"<td class='tr'><strong>{_fmt_ms(b.get('actual_p90_ms'))}</strong></td>"
                f"<td class='tc'>{b['samples_succeeded']}/{b['samples_requested']}</td>"
                f"<td class='tc'>{_badge_html(b['status'])}</td></tr>"
            )
        else:
            ttft_rows.append(
                f"<tr class='muted-row'><td>{_esc(b['label'])}</td>"
                f"<td class='tr'>{b['official_avg_ms']:.0f} ms</td><td class='tr'>≤ {b['pass_avg_ms']:.0f} ms</td>"
                f"<td class='tr'>—</td><td class='tr'>—</td>"
                f"<td class='tr'>{b['official_p90_ms']:.0f} ms</td><td class='tr'>≤ {b['pass_p90_ms']:.0f} ms</td>"
                f"<td class='tr'>—</td><td class='tc'>0/0</td>"
                f"<td class='tc'>{_badge_html('NOT_RUN', '未执行')}</td></tr>"
            )

    # Section 四: TPOT
    tpot_rows = []
    for lbl, off_v, lim_v, act_v, ok in [
        ("TPOT avg", 25, 33, tpot.get("avg_ms"), tpot.get("pass_avg")),
        ("TPOT P50", 29, 38, tpot.get("p50_ms"), tpot.get("pass_p50")),
        ("TPOT P90", 35, 46, tpot.get("p90_ms"), tpot.get("pass_p90")),
    ]:
        st_badge = _badge_html("PASS" if ok else "FAIL") if tpot.get("executed") else _badge_html("NOT_RUN", "未执行")
        tpot_rows.append(
            f"<tr><td><strong>{lbl}</strong></td><td class='tr'>{off_v} ms</td><td class='tr'>≤ {lim_v} ms</td>"
            f"<td class='tr'><strong>{_fmt_ms(act_v)}</strong></td><td class='tc'>{st_badge}</td></tr>"
        )

    # Section 五: Cache
    if cache_res.get("executed"):
        hr_val = f"{cache_res['hit_rate_pct']}%" if cache_res.get("hit_rate_pct") is not None else "缺失"
        hr_badge = _badge_html("PASS" if (cache_res.get("hit_pass") and cache_res.get("checklist_diff_pass")) else "FAIL")
        ttl_val = f"{cache_res.get('wait_seconds')}s 后仍命中" if cache_res.get("ttl_ok") else f"{cache_res.get('wait_seconds')}s 后未达标"
        ttl_badge = _badge_html("PASS" if cache_res.get("ttl_ok") else "FAIL")
    else:
        hr_val, hr_badge = "未执行", _badge_html("NOT_RUN", "未执行")
        ttl_val, ttl_badge = "未执行", _badge_html("NOT_RUN", "未执行")

    # Section 7.1: arxivmath detail
    if arx.get("executed"):
        sub_tbl = ""
        if ad.get("subsets"):
            sub_rows = "".join(
                f"<tr><td class='mono'>{_esc(s['name'])}</td><td class='tr'>{_esc(s.get('num', '—'))}</td><td class='tr'><strong>{_esc(s.get('score', '—'))}%</strong></td></tr>"
                for s in ad["subsets"]
            )
            sub_tbl = (
                '<table><thead><tr><th>ArXiv-Math 子集</th><th class="tr">有效完成题数</th><th class="tr">实测得分</th></tr></thead>'
                f'<tbody>{sub_rows}</tbody></table>'
            )
        ps = ad.get("perf_summary") or {}
        perf_li = ""
        if ps:
            usg = ps.get("usage") or {}
            ot = usg.get("output_tokens") or {}
            tt = ps.get("ttft") or {}
            tp = ps.get("tpot") or {}
            tpot_ms = round(tp["mean"] * 1000, 2) if isinstance(tp.get("mean"), (int, float)) else "—"
            perf_li = (
                f"<li><strong>Token 消耗与推理画像</strong>：总消耗 <code>{usg.get('total_tokens_count', '—'):,}</code> tokens"
                f"（输入 <code>{usg.get('total_input_tokens', '—'):,}</code>，输出 <code>{usg.get('total_output_tokens', '—'):,}</code>）；"
                f"单题输出均值 <code>{ot.get('mean', '—')}</code> / P50 <code>{ot.get('50%', '—')}</code> / P75 <code>{ot.get('75%', '—')}</code> / Max <code>{ot.get('max', '—')}</code> tokens；"
                f"TTFT 均值 <code>{tt.get('mean', '—')}s</code>，TPOT 均值 <code>{tpot_ms} ms</code>。</li>"
            )
        arx_detail_html = (
            f"<ul><li><strong>评测工具</strong>：<code>yuanji-bench eval bench arxivmath</code>（<code>{_esc(ad.get('source_file', 'eval_summary.json'))}</code>）</li>"
            f"<li><strong>实测得分</strong>：<strong>{arx.get('score'):.4f}%</strong>（原厂基线 <code>64.7959%</code>，差异 <strong>{arx.get('diff_pct'):+.2f}%</strong>，要求差异 ≤ 5%）</li>"
            f"<li><strong>样本覆盖</strong>：有效完成 <code>{_esc(ad.get('num_samples', '—'))}</code> 题 ｜ 异常/欠费跳过 <code>{_esc(ad.get('skipped_count', 0))}</code> 题 ｜ 耗时 <code>{_esc(ad.get('elapsed_seconds', '—'))}s</code></li>"
            f"{perf_li}"
            + (f"<li><strong>截断与断流原因说明</strong>：{_esc(ad['analysis_note'])}</li>" if ad.get("analysis_note") else "")
            + (f"<li><strong>资金不足详情</strong>：{_esc(ad['quota_note'])}</li>" if ad.get("quota_note") else "")
            + "</ul>"
            + sub_tbl
        )
    else:
        arx_detail_html = f'<div class="empty-box">{_esc(arx.get("reason", "未执行"))}</div>'

    # Section 7.2: compat #1~#14 details
    compat_detail_blocks = []
    for g in compat_14:
        g_cases = cases_by_grp.get(g["key"], [])
        rows_html = []
        for c in g_cases:
            tok_s = f"{c.get('prompt_tokens') if c.get('prompt_tokens') is not None else '—'}/{c.get('output_tokens') if c.get('output_tokens') is not None else '—'}"
            extra_resp = ""
            if c.get("status") in ("failed", "blocked") and c.get("response_excerpt"):
                extra_resp = f'<div class="excerpt">脱敏响应: {_esc(str(c["response_excerpt"])[:320])}</div>'
            rows_html.append(
                f"<tr><td class='mono nw'>{_esc(c['case_id'])}</td><td class='tc nw'>{_esc(c['protocol'])}</td>"
                f"<td>{_esc(c['name'])}</td><td class='tc nw'>{_esc(c['level'])}</td>"
                f"<td class='tc nw'>{_badge_html(c['status'])}</td>"
                f"<td class='tr mono nw'>{_esc(c.get('http_status') or '—')}</td>"
                f"<td class='tr nw'>{_fmt_ms(c.get('e2e_ms'))}</td><td class='tr nw'>{_fmt_ms(c.get('ttft_ms'))}</td>"
                f"<td class='tc mono nw'>{tok_s}</td><td class='mono sm'>{_esc(_fmt_req_ids(c.get('request_ids')))}</td>"
                f"<td class='diag-col'>{_esc(c.get('diagnosis') or '')}{extra_resp}</td></tr>"
            )
        tbl_html = (
            '<table class="detail-tbl"><thead><tr><th class="nw">ID</th><th class="nw">协议</th><th>检查内容</th><th class="nw">等级</th><th class="nw">结果</th>'
            '<th class="nw">HTTP</th><th class="nw">E2E</th><th class="nw">TTFT</th><th class="nw">In/Out</th><th>Request ID</th><th class="diag-col">详细诊断</th></tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody></table>'
            if rows_html
            else '<div class="empty-box">本次模式未执行该项用例</div>'
        )
        compat_detail_blocks.append(
            f'<div class="detail-group" id="detail-compat-{g["id"]}">'
            f'<div class="dg-hdr"><h4>#{g["id"]} {_esc(g["name"])}</h4>'
            f'<div>功能 {_badge_html(g["functional_verdict"])} ｜ 兼容 {_badge_html(g["compatibility_verdict"])}</div></div>'
            f'<p class="req-note"><strong>标准文档要求：</strong>{_esc(g["requirement"])}</p>'
            f'{tbl_html}</div>'
        )

    # Section 7.3: TTFT & TPOT detail summary + per-sample if available
    exec_buckets = [b for b in ttft_5 if b.get("executed")]
    if exec_buckets:
        b_summary_rows = "".join(
            f"<tr><td><strong>{_esc(b['label'])}</strong></td><td class='tr'>~{_esc(b.get('nominal_target_tokens', '—'))}</td>"
            f"<td class='tr'>{_esc(b.get('avg_prompt_tokens') or '—')}</td><td class='tr'>{_esc(b.get('avg_output_tokens') or '—')}</td>"
            f"<td class='tc'>{b['samples_succeeded']}/{b['samples_requested']}</td>"
            f"<td class='tr'><strong>{_fmt_ms(b.get('actual_avg_ms'))}</strong></td><td class='tr'>{_fmt_ms(b.get('actual_p50_ms'))}</td>"
            f"<td class='tr'><strong>{_fmt_ms(b.get('actual_p90_ms'))}</strong></td>"
            f"<td class='tr'>{_fmt_ms(b.get('actual_avg_e2e_ms'))}</td><td class='tr'>{_fmt_ms(b.get('actual_avg_tpot_ms'))}</td>"
            f"<td class='tc'>{b.get('unexpected_cache_hits', 0)}</td><td class='tc'>{_badge_html(b['status'])}</td></tr>"
            for b in exec_buckets
        )
        ttft_detail_html = (
            '<table><thead><tr><th>分档</th><th class="tr">目标 Token</th><th class="tr">均输入</th><th class="tr">均输出</th>'
            '<th class="tc">成功/请求</th><th class="tr">avg TTFT</th><th class="tr">P50 TTFT</th><th class="tr">P90 TTFT</th>'
            '<th class="tr">avg E2E</th><th class="tr">avg TPOT</th><th class="tc">意外命中</th><th class="tc">结论</th></tr></thead>'
            f'<tbody>{b_summary_rows}</tbody></table>'
        )
        for b in exec_buckets:
            samples = b.get("samples") or []
            if samples:
                s_rows = "".join(
                    f"<tr><td class='tc'>{s['index']}</td><td class='tr mono'>{_esc(s.get('http_status') or '—')}</td>"
                    f"<td class='tr'>{s.get('prompt_tokens') if s.get('prompt_tokens') is not None else '—'}</td>"
                    f"<td class='tr'>{s.get('output_tokens') if s.get('output_tokens') is not None else '—'}</td>"
                    f"<td class='tr'>{s.get('cached_tokens') if s.get('cached_tokens') is not None else '—'}</td>"
                    f"<td class='tr'>{_fmt_ms(s.get('ttft_ms'))}</td><td class='tr'>{_fmt_ms(s.get('tpot_ms'))}</td>"
                    f"<td class='tr'>{_fmt_ms(s.get('e2e_ms'))}</td><td class='mono sm'>{_esc(_fmt_req_ids(s.get('request_ids')))}</td>"
                    f"<td class='tc'>{_badge_html('PASS', 'OK') if s.get('ok') else _badge_html('FAIL', str(s.get('error') or 'FAIL')[:40])}</td></tr>"
                    for s in samples
                )
                ttft_detail_html += (
                    f'<div class="detail-group"><h4>分档 {_esc(b["label"])} 逐样本明细</h4>'
                    '<table><thead><tr><th>#</th><th>HTTP</th><th>Prompt Tok</th><th>Out Tok</th><th>Cached Tok</th>'
                    '<th>TTFT</th><th>TPOT</th><th>E2E</th><th>Request ID</th><th>状态</th></tr></thead>'
                    f'<tbody>{s_rows}</tbody></table></div>'
                )
    else:
        ttft_detail_html = '<div class="empty-box">本次未执行 TTFT/TPOT 采样</div>'

    # Section 7.4: Cache detail
    if cache_res.get("executed"):
        cache_detail_html = (
            '<table><thead><tr><th>阶段</th><th class="tr">HTTP</th><th class="tr">Prompt Tokens</th><th class="tr">Cache 读/写</th><th class="tr">TTFT</th><th class="tr">E2E</th><th>Request ID</th></tr></thead><tbody>'
            f"<tr><td>1. Warm (~70k)</td><td class='tr mono'>{_esc(cache_res.get('warm_http') or '—')}</td>"
            f"<td class='tr'>{_esc(cache_res.get('warm_prompt_tokens') or '—')}</td>"
            f"<td class='tr'>write={_esc(cache_res.get('warm_cache_write_tokens') if cache_res.get('warm_cache_write_tokens') is not None else '—')}</td>"
            f"<td class='tr'>{_fmt_ms(cache_res.get('warm_ttft_ms'))}</td><td class='tr'>{_fmt_ms(cache_res.get('warm_e2e_ms'))}</td>"
            f"<td class='mono sm'>{_esc(_fmt_req_ids(cache_res.get('warm_request_ids')))}</td></tr>"
            f"<tr><td>2. 等待 TTL 窗口</td><td class='tc'>—</td><td class='tc'>—</td><td class='tc'>间隔 {_esc(cache_res.get('wait_seconds'))}s</td>"
            f"<td class='tc'>—</td><td class='tc'>—</td><td class='tc'>—</td></tr>"
            f"<tr><td>3. Probe (byte-exact)</td><td class='tr mono'>{_esc(cache_res.get('probe_http') or '—')}</td>"
            f"<td class='tr'>{_esc(cache_res.get('probe_prompt_tokens') or '—')}</td>"
            f"<td class='tr'>read={_esc(cache_res.get('probe_cached_tokens') if cache_res.get('probe_cached_tokens') is not None else '—')} (<strong>{_esc(cache_res.get('hit_rate_pct'))}%</strong>)</td>"
            f"<td class='tr'>{_fmt_ms(cache_res.get('probe_ttft_ms'))}</td><td class='tr'>{_fmt_ms(cache_res.get('probe_e2e_ms'))}</td>"
            f"<td class='mono sm'>{_esc(_fmt_req_ids(cache_res.get('probe_request_ids')))}</td></tr></tbody></table>"
            f"<p class='req-note'>TTFT 加速比：<strong>{_esc(cache_res.get('ttft_speedup_x') or '—')}x</strong> ｜ 结论：{_esc(cache_res.get('reason'))}</p>"
        )
    else:
        cache_detail_html = '<div class="empty-box">本次未执行 70k Warm → 30s → Probe 缓存验证</div>'

    kd_html = "".join(
        f"<li><code>{_esc(k['id'])}</code> ({_esc(k['protocol'])} · <code>{_esc(k['scope'])}</code>)：{_esc(k['description'])}</li>"
        for k in (ev.get("known_differences") or [])
    )

    mstats = monitor.get("stats") or {}
    mon_line = (
        f"CPU 均值/峰值 {mstats['cpu_pct']['avg']}%/{mstats['cpu_pct']['max']}%，内存 {mstats['mem_pct']['avg']}%/{mstats['mem_pct']['max']}%，"
        f"客户端瓶颈：{'存在' if monitor.get('client_bottleneck_detected') else '无'}"
        if mstats
        else "未采集"
    )

    md_payload = render_markdown(run_data).replace("</script>", "<\\/script>")
    json_payload = json.dumps(run_data, ensure_ascii=False, indent=2).replace("</script>", "<\\/script>")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kimi-K3.1-Pro 供应商自测基线验收报告</title>
<style>
@page {{ size: A4; margin: 12mm 10mm; }}
* {{ box-sizing: border-box; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
  background: #f8fafc; color: #0f172a; font-size: 13px; line-height: 1.55; margin: 0; padding: 24px 24px 64px;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
.container {{ max-width: 1140px; margin: 0 auto; }}
.hero {{ background: #ffffff; border: 1px solid #e2e8f0; border-top: 4px solid #1d4ed8; border-radius: 10px; padding: 20px 24px; margin-bottom: 16px; }}
.hero h1 {{ margin: 0 0 8px; font-size: 22px; color: #0f172a; }}
.meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 8px 18px; font-size: 12.5px; color: #334155; margin-top: 10px; }}
.nav-pills {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }}
.nav-pills a {{ font-size: 11.5px; padding: 3px 10px; background: #f1f5f9; border: 1px solid #e2e8f0; border-radius: 999px; color: #334155; }}
.nav-pills a:hover {{ background: #e2e8f0; text-decoration: none; }}
.toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
.copy-btn {{ display: inline-flex; align-items: center; gap: 5px; padding: 6px 12px; font-size: 12px; font-weight: 500;
  color: #1e293b; background: #fff; border: 1px solid #cbd5e1; border-radius: 6px; cursor: pointer; }}
.copy-btn:hover {{ background: #f1f5f9; }}
.copy-btn.copied {{ color: #15803d; background: #f0fdf4; border-color: #86efac; }}
.note-box {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 11px 15px; margin-bottom: 16px; font-size: 12.5px; color: #334155; }}
.note-box strong {{ color: #0f172a; }}
.note-box ul {{ margin: 6px 0 0 18px; padding: 0; }}
.note-box li {{ margin: 3px 0; }}
section {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px 22px; margin-bottom: 16px; }}
.part-banner {{ background: #1e293b; color: #fff; padding: 10px 18px; border-radius: 8px; font-size: 15px; font-weight: 700; margin: 22px 0 12px; }}
h2 {{ margin: 0 0 12px; font-size: 16.5px; color: #0f172a; padding-bottom: 8px; border-bottom: 2px solid #e2e8f0; display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }}
h3 {{ margin: 16px 0 8px; font-size: 14.5px; color: #1e293b; }}
h4 {{ margin: 0; font-size: 13.5px; color: #0f172a; }}
.callout {{ background: #f8fafc; border: 1px solid #e2e8f0; padding: 9px 13px; border-radius: 6px; margin: 10px 0 14px; font-size: 12.5px; color: #334155; }}
.table-scroll {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; margin: 8px 0 12px; font-size: 12.2px; }}
th, td {{ border: 1px solid #e2e8f0; padding: 7px 9px; vertical-align: top; text-align: left; }}
thead th {{ background: #f1f5f9; font-weight: 600; color: #1e293b; white-space: nowrap; }}
tbody tr:nth-child(even) {{ background: #fcfdff; }}
tr.muted-row td {{ color: #94a3b8; background: #f8fafc; }}
.tc {{ text-align: center; }}
.tr {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.nw {{ white-space: nowrap; }}
.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; }}
.sm {{ font-size: 11px; max-width: 170px; word-break: break-all; }}
.diag-col {{ word-break: break-word; overflow-wrap: anywhere; }}
.badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; }}
.b-pass {{ background: #dcfce7; color: #166534; }}
.b-fail {{ background: #fee2e2; color: #991b1b; }}
.b-obs  {{ background: #fef3c7; color: #92400e; }}
.b-blk  {{ background: #fce7f3; color: #9d174d; }}
.b-skip {{ background: #f1f5f9; color: #475569; }}
.chart-svg {{ width: 100%; height: auto; display: block; border: 1px solid #e2e8f0; border-radius: 8px; margin: 10px 0; }}
.empty-box {{ padding: 12px 14px; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; color: #64748b; font-size: 12.5px; }}
.detail-group {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; margin: 12px 0; background: #fff; page-break-inside: avoid; }}
.dg-hdr {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px; flex-wrap: wrap; }}
.req-note {{ margin: 4px 0 8px; font-size: 12px; color: #475569; }}
.excerpt {{ margin-top: 4px; padding: 5px 8px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 4px; font-family: ui-monospace, Menlo, monospace; font-size: 11px; color: #475569; word-break: break-all; }}
a {{ color: #1d4ed8; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
.footer {{ text-align: center; color: #94a3b8; font-size: 11.5px; margin-top: 24px; }}
@media print {{
  body {{ background: #fff; padding: 0; font-size: 11px; }}
  .container {{ max-width: 100%; }}
  .toolbar, .nav-pills {{ display: none !important; }}
  section {{ padding: 12px 14px; margin-bottom: 10px; break-inside: auto; }}
  .part-banner, h2, h3 {{ break-after: avoid; page-break-after: avoid; }}
  .table-scroll {{ overflow: visible !important; }}
  table {{ font-size: 9.2px; width: 100%; table-layout: auto; }}
  th, td {{ padding: 4px 5px; word-break: break-word; }}
  thead th {{ white-space: nowrap; }}
  .nw {{ white-space: nowrap !important; }}
  .tr {{ white-space: nowrap; }}
  .mono {{ font-size: 8.6px; }}
  .sm {{ font-size: 8px; max-width: 96px; word-break: break-all; }}
  .diag-col {{ max-width: 210px; word-break: break-word; overflow-wrap: anywhere; }}
  table.detail-tbl {{ font-size: 8.3px; }}
  table.detail-tbl th, table.detail-tbl td {{ padding: 3px 4px; }}
  .badge {{ font-size: 8.6px; padding: 1px 5px; }}
  .detail-group {{ break-inside: avoid; page-break-inside: avoid; padding: 9px 10px; margin: 8px 0; }}
  .chart-svg {{ break-inside: avoid; page-break-inside: avoid; }}
}}
</style>
</head>
<body>
<div class="container">
  <div class="hero">
    <h1>Kimi-K3.1-Pro 供应商自测基线验收报告</h1>
    <div>总体结论：{_badge_html(ev.get('overall_verdict', ''), ev.get('overall_label', ''))}</div>
    <div class="meta-grid">
      <div><strong>脱敏 Base URL：</strong><span class="mono">{_esc(meta.get('base_url_masked'))}</span></div>
      <div><strong>原厂别名 / 实际回显：</strong><span class="mono">{_esc(meta.get('model'))}</span> / <span class="mono">{_esc(ev.get('model_echoes') or '—')}</span></div>
      <div><strong>接口验证采集时间：</strong>{_esc(meta.get('started_at'))} ~ {_esc(meta.get('finished_at'))}</div>
      <div><strong>三协议探活状态：</strong>Chat={_esc((protocols.get('chat') or {}).get('status'))} ｜ Responses={_esc((protocols.get('responses') or {}).get('status'))} ｜ Messages={_esc((protocols.get('messages') or {}).get('status'))}</div>
      <div><strong>兼容用例统计：</strong>执行 {cnt.get('executed', 0)}/{cnt.get('defined', 0)}（通过 {cnt.get('passed', 0)} · 失败 {cnt.get('failed', 0)} · 观察 {cnt.get('observed', 0)} · 跳过 {cnt.get('skipped', 0)} · 阻塞 {cnt.get('blocked', 0)}）</div>
      <div><strong>对齐标准：</strong>《Kimi-K3.1-Pro 供应商自测基线标准》</div>
    </div>
    <div class="nav-pills">
      <a href="#sec-checklist">六、自测 Checklist</a>
      <a href="#sec-arxivmath">一、效果要求</a>
      <a href="#sec-compat">二、功能兼容性要求</a>
      <a href="#sec-ttft">三、TTFT 基线</a>
      <a href="#sec-tpot">四、TPOT 基线</a>
      <a href="#sec-cache">五、缓存基线</a>
      <a href="#sec-details">七、逐项检查详情</a>
    </div>
    <div class="toolbar">
      <button type="button" class="copy-btn" onclick="copyPayload('report-md', this)">📋 一键复制完整报告 (Markdown)</button>
      <button type="button" class="copy-btn" onclick="copyPayload('report-json', this)">📋 一键复制结构化 JSON</button>
      <button type="button" class="copy-btn" onclick="window.print()">🖨 打印 / 导出 PDF</button>
    </div>
  </div>

  {alert_html}

  <div class="part-banner" id="sec-checklist">总览：六、自测 Checklist（准出总表）</div>
  <section>
    <h2><span>自测 Checklist（对应标准文档第六章 + 必跑效果项）</span></h2>
    <div class="table-scroll">
    <table>
      <thead><tr><th class="tc">#</th><th>检查项</th><th>通过标准</th><th class="tc">自测结果</th><th>实测依据</th></tr></thead>
      <tbody>{"".join(checklist_rows)}</tbody>
    </table>
    </div>
  </section>

  <div class="part-banner">逐项验证结果（严格一一对应标准文档 一 ～ 五 章）</div>

  <section id="sec-arxivmath">
    <h2><span>一、效果要求（arxivmath）</span> {_badge_html(arx.get('status', 'NOT_RUN'), arx.get('verdict_label', '未执行'))}</h2>
    <div class="callout">验收要求：分数差异在 5% 以内（原厂基线 <strong>64.7959</strong>，达标线 <strong>≥ 61.5561</strong>）。</div>
    <div class="table-scroll">
    <table>
      <thead><tr><th>评测集</th><th class="tr">原厂分数</th><th class="tc">必跑</th><th class="tr">达标线(差异≤5%)</th><th class="tr">实测分数</th><th class="tr">差异</th><th class="tc">有效/跳过</th><th class="tc">结论</th><th>链接</th></tr></thead>
      <tbody>
        <tr>
          <td class="mono"><strong>{_esc(arx.get('dataset', 'arxivmath'))}</strong></td>
          <td class="tr">{arx.get('official_score', 64.7959)}</td>
          <td class="tc">yes</td>
          <td class="tr">≥ {arx.get('min_pass_score', 61.5561)}</td>
          <td class="tr"><strong>{arx_score_s}</strong></td>
          <td class="tr">{arx_diff_s}</td>
          <td class="tc">{_esc(arx_samples_s)}</td>
          <td class="tc">{_badge_html(arx.get('status', 'NOT_RUN'), arx.get('verdict_label', '未执行'))}</td>
          <td><a href="{_esc(arx.get('url', 'https://matharena.ai/arxivmath/'))}" target="_blank" rel="noopener noreferrer">{_esc(arx.get('url', 'https://matharena.ai/arxivmath/'))}</a></td>
        </tr>
      </tbody>
    </table>
    </div>
    <p class="req-note">{_esc(arx.get('reason', ''))}</p>
    {arx_analysis_html}
    {arx_quota_callout}
  </section>

  <section id="sec-compat">
    <h2><span>二、功能兼容性要求（#1 ~ #14 逐项验收）</span> <span>已覆盖 {ev.get('compat_14_covered', 0)}/14 项</span></h2>
    <div class="callout">功能达标与兼容性对齐分别验收；点击每项名称可直达文末对应验证明细。</div>
    <div class="table-scroll">
    <table>
      <thead><tr><th class="tc">#</th><th>检查项</th><th class="tc">功能达标结论</th><th class="tc">兼容性对齐结论</th><th class="tc">Chat</th><th class="tc">Responses</th><th class="tc">Messages</th><th>检查摘要</th></tr></thead>
      <tbody>{"".join(compat_rows)}</tbody>
    </table>
    </div>
    <h3>版本差异与验收判定</h3>
    <ul>{kd_html}
      <li><strong>缺证据不算通过</strong>：正常功能遇到鉴权/限流/余额不足/流未完成/未执行时均不得判通过；通过、失败、观察、跳过、阻塞严格分开统计。</li>
    </ul>
  </section>

  <section id="sec-ttft">
    <h2><span>三、TTFT 基线（按输入长度分档）</span> {_badge_html('PASS' if ttft_tpot.get('ttft_passed') else ('NOT_RUN' if not ttft_tpot.get('executed') else 'FAIL'))}</h2>
    <div class="callout">测试条件：<code>stream=true</code>，<code>max_tokens=256</code>，无缓存命中（冷请求）；达标线 avg ≤ 基线×1.3，P90 ≤ 基线×1.5。当前模式：<code>{_esc(ttft_tpot.get('mode', 'skip'))}</code>，每档样本：<code>{_esc(ttft_tpot.get('samples_per_bucket', 0))}</code>。</div>
    <div class="table-scroll">
    <table>
      <thead><tr><th>输入长度区间</th><th class="tr">原厂 avg</th><th class="tr">达标 avg</th><th class="tr">实测 avg</th><th class="tr">偏差</th><th class="tr">原厂 P90</th><th class="tr">达标 P90</th><th class="tr">实测 P90</th><th class="tc">样本</th><th class="tc">结论</th></tr></thead>
      <tbody>{"".join(ttft_rows)}</tbody>
    </table>
    </div>
    {_svg_ttft_bar_chart(ttft_5)}
  </section>

  <section id="sec-tpot">
    <h2><span>四、TPOT 基线</span> {_badge_html('PASS' if tpot.get('passed') else ('NOT_RUN' if not tpot.get('executed') else 'FAIL'))}</h2>
    <div class="table-scroll">
    <table>
      <thead><tr><th>指标</th><th class="tr">原厂基线值</th><th class="tr">达标线 (≤基线×1.3)</th><th class="tr">实测值</th><th class="tc">结论</th></tr></thead>
      <tbody>{"".join(tpot_rows)}</tbody>
    </table>
    </div>
    {_svg_tpot_bar_chart(tpot)}
  </section>

  <section id="sec-cache">
    <h2><span>五、缓存基线</span> {_badge_html('PASS' if cache_res.get('passed') else ('NOT_RUN' if not cache_res.get('executed') else 'FAIL'))}</h2>
    <div class="table-scroll">
    <table>
      <thead><tr><th>指标</th><th>原厂基线值</th><th>达标线</th><th>实测值</th><th class="tc">结论</th><th>测试方法</th></tr></thead>
      <tbody>
        <tr><td><strong>缓存命中率（90%前缀重复）</strong></td><td>89.4%</td><td>≥ 85%（Checklist 差 ≤ 5%）</td><td><strong>{_esc(hr_val)}</strong></td><td class="tc">{hr_badge}</td><td>发相同前缀 prompt，第二次请求检查 <code>cached_tokens</code></td></tr>
        <tr><td><strong>TTL（缓存存活时长）</strong></td><td>~50s（1min 起失效）</td><td>≥ 30s</td><td><strong>{_esc(ttl_val)}</strong></td><td class="tc">{ttl_badge}</td><td>warm 后间隔 30s 再次请求，检查仍命中</td></tr>
      </tbody>
    </table>
    </div>
    <div class="callout">四步缓存测试方法：1. Warm (~70k tokens <code>messages[0]</code>) → 2. 等待 30s → 3. Probe (byte-exact <code>messages[0]</code> + assistant/user 尾部) → 4. 命中率 = <code>cached_tokens / prompt_tokens</code> ≥ 80%（达标 ≥ 85%）。{_esc(' ｜ 实测：' + str(cache_res.get('reason')) if cache_res.get('executed') else '')}</div>
  </section>

  <div class="part-banner" id="sec-details">七、逐项检查详情（每一项验证明细）</div>
  <section>
    <h3>7.1 一、效果要求（arxivmath）验证明细</h3>
    {arx_detail_html}

    <h3>7.2 二、功能兼容性要求（#1 ~ #14）逐项验证明细</h3>
    {"".join(compat_detail_blocks)}

    <h3>7.3 三 & 四、TTFT / TPOT 分档与逐样本验证明细</h3>
    <div class="table-scroll">{ttft_detail_html}</div>

    <h3>7.4 五、缓存基线（Warm → 30s → Probe）验证明细</h3>
    <div class="table-scroll">{cache_detail_html}</div>

    <h3>7.5 可观测性、客户端环境与脱敏声明</h3>
    <ul>
      <li><strong>Request ID 采集位置分布</strong>：<code>{_esc(ev.get('request_id_locations') or '未采集到')}</code></li>
      <li><strong>客户端资源观测</strong>：{_esc(mon_line)}</li>
      <li><strong>脱敏声明</strong>：所有产物均经过多层脱敏校验，不含 API Key、鉴权头或个人宿主机路径。</li>
    </ul>
  </section>

  <div class="footer">由 kimi-api-check 生成 · 严格对标《Kimi-K3.1-Pro 供应商自测基线标准》</div>
</div>
<script type="text/plain" id="report-md">{md_payload}</script>
<script type="application/json" id="report-json">{json_payload}</script>
<script>
function _fbCopy(text){{
  var ta=document.createElement('textarea');
  ta.value=text;ta.style.position='fixed';ta.style.opacity='0';ta.style.left='-9999px';
  document.body.appendChild(ta);ta.focus();ta.select();
  try{{document.execCommand('copy');}}finally{{document.body.removeChild(ta);}}
}}
function copyPayload(id,btn){{
  var el=document.getElementById(id);if(!el)return;
  var text=el.textContent||'';
  var done=function(){{
    if(!btn)return;
    var old=btn.getAttribute('data-orig')||btn.textContent;
    btn.setAttribute('data-orig',old);
    btn.classList.add('copied');btn.textContent='✓ 已复制';
    clearTimeout(btn._t);
    btn._t=setTimeout(function(){{btn.classList.remove('copied');btn.textContent=old;}},1600);
  }};
  if(navigator.clipboard&&window.isSecureContext){{
    navigator.clipboard.writeText(text).then(done,function(){{_fbCopy(text);done();}});
  }}else{{_fbCopy(text);done();}}
}}
</script>
</body>
</html>"""


def find_chrome_binary() -> Optional[str]:
    for cand in ("google-chrome", "chromium", "chromium-browser", "/usr/bin/google-chrome", "/usr/bin/chromium"):
        p = shutil.which(cand)
        if p:
            return p
    return None


def render_pdf_from_html(html_path: Path, pdf_path: Path) -> Tuple[bool, str]:
    chrome = find_chrome_binary()
    if not chrome:
        return False, "未检测到 Chrome/Chromium，已跳过 PDF 渲染（report.html 已生成）"
    cmd = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        html_path.resolve().as_uri(),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 1000:
            return True, f"PDF 渲染成功 ({pdf_path.stat().st_size // 1024} KB)"
        return False, f"Chrome PDF 渲染失败 (exit={proc.returncode}): {(proc.stderr or '')[:160]}"
    except Exception as exc:
        return False, f"Chrome PDF 渲染异常: {exc}"


def write_all_reports(run_data: Dict[str, Any], out_dir: Path, generate_pdf: bool = True) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "report.md"
    html_path = out_dir / "report.html"
    pdf_path = out_dir / "report.pdf"

    md_path.write_text(render_markdown(run_data), encoding="utf-8")
    html_path.write_text(render_html(run_data), encoding="utf-8")

    pdf_ok = False
    pdf_msg = "已跳过 (--no-pdf)"
    if generate_pdf:
        pdf_ok, pdf_msg = render_pdf_from_html(html_path, pdf_path)

    return {
        "report_md": str(md_path),
        "report_html": str(html_path),
        "report_pdf": str(pdf_path) if pdf_ok else None,
        "pdf_ok": pdf_ok,
        "pdf_message": pdf_msg,
    }
