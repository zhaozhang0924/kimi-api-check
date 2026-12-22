"""Report generator (Markdown + Doc-2-styled Enterprise HTML with inline SVG charts + Headless Chrome PDF).

STRICT SECTION ORDERING (Owner Requirement):
  0. 顶部执行总览 (Executive Summary)
  1. 第一部分：供应商自测基线标准验收（对方要求 — 置顶）
  2. 第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据 — 置后）
"""

from __future__ import annotations

import html
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _fmt_ms(val: Optional[float]) -> str:
    if val is None:
        return "—"
    if val >= 1000:
        return f"{val:,.0f} ms"
    return f"{val:.1f} ms"


def _fmt_num(val: Optional[float], suffix: str = "") -> str:
    if val is None:
        return "—"
    if isinstance(val, int) or (isinstance(val, float) and val.is_integer()):
        return f"{int(val):,}{suffix}"
    return f"{val:,.2f}{suffix}"


def _badge_html(status: str, label: Optional[str] = None) -> str:
    s = (status or "").upper()
    text = label or status
    if s in ("PASS", "PASSED", "通过", "达标", "对齐", "AVAILABLE", "成功"):
        cls = "pill pill-pass"
    elif s in ("FAIL", "FAILED", "失败", "不达标", "存在偏差", "P0", "ERROR"):
        cls = "pill pill-fail"
    elif s in ("OBSERVED", "CONDITIONAL_PASS", "观察", "P1", "基本对齐(含观察项)", "部分验证(观察)", "需独立1h证据", "达标(功能可用)"):
        cls = "pill pill-warn"
    elif s in ("BLOCKED", "受阻"):
        cls = "pill pill-block"
    else:
        cls = "pill pill-neutral"
    return f'<span class="{cls}">{_esc(text)}</span>'


# ---------------------------------------------------------------------------
# Inline SVG Charts (Zero external JS/CSS dependencies — crisp in HTML & PDF)
# ---------------------------------------------------------------------------

def _svg_ttft_bar_chart(buckets: List[Dict[str, Any]]) -> str:
    if not buckets:
        return '<div class="empty-chart">本次未执行 TTFT 分档测试</div>'
    w, h = 760, 260
    pad_l, pad_r, pad_t, pad_b = 58, 20, 34, 46
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    max_v = 1000.0
    for b in buckets:
        for k in ("official_avg_ms", "pass_avg_ms", "actual_avg_ms", "actual_p90_ms"):
            v = b.get(k)
            if v is not None:
                max_v = max(max_v, float(v))
    max_v = math.ceil(max_v / 1000.0) * 1000.0

    def y_of(v: float) -> float:
        return pad_t + plot_h * (1.0 - min(v, max_v) / max_v)

    lines: List[str] = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="TTFT 分档对比图">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="8" fill="#ffffff"/>',
    ]
    # Grid lines
    for i in range(5):
        gv = max_v * i / 4.0
        gy = y_of(gv)
        lines.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="#e5e7eb" stroke-dasharray="3,3"/>')
        lines.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="10" fill="#6b7280">{int(gv):,}</text>')

    group_w = plot_w / max(1, len(buckets))
    bar_w = min(22.0, group_w * 0.20)
    series = [
        ("official_avg_ms", "#94a3b8", "原厂基线 avg"),
        ("pass_avg_ms", "#f59e0b", "达标上限 avg (×1.3)"),
        ("actual_avg_ms", "#10b981", "实测 avg"),
        ("actual_p90_ms", "#3b82f6", "实测 P90"),
    ]
    # Legend
    lx = pad_l
    for _, col, lbl in series:
        lines.append(f'<rect x="{lx}" y="10" width="10" height="10" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx + 14}" y="19" font-size="11" fill="#374151">{_esc(lbl)}</text>')
        lx += 145

    for idx, b in enumerate(buckets):
        cx = pad_l + group_w * idx + group_w * 0.5
        start_x = cx - (bar_w * len(series) + 4 * (len(series) - 1)) / 2.0
        for s_idx, (key, col, _) in enumerate(series):
            val = b.get(key)
            if val is None:
                continue
            val_f = float(val)
            bx = start_x + s_idx * (bar_w + 4)
            by = y_of(val_f)
            bh = max(1.0, pad_t + plot_h - by)
            fill_c = "#ef4444" if (key == "actual_avg_ms" and not b.get("pass_avg")) else col
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{fill_c}"/>')
            lines.append(f'<text x="{bx + bar_w / 2:.1f}" y="{by - 3:.1f}" text-anchor="middle" font-size="9" fill="#374151">{int(val_f)}</text>')
        lines.append(f'<text x="{cx:.1f}" y="{h - 18}" text-anchor="middle" font-size="11" font-weight="600" fill="#111827">{_esc(b["label"])}</text>')

    lines.append(f'<text x="{pad_l - 42}" y="{pad_t - 10}" font-size="10" fill="#6b7280">ms</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _svg_tpot_bar_chart(tpot: Dict[str, Any]) -> str:
    if not tpot or not tpot.get("executed"):
        return '<div class="empty-chart">本次未执行 TPOT 统计</div>'
    metrics = [
        ("TPOT avg", tpot.get("official_avg_ms", 25.0), tpot.get("pass_avg_ms", 33.0), tpot.get("avg_ms"), tpot.get("pass_avg")),
        ("TPOT P50", tpot.get("official_p50_ms", 29.0), tpot.get("pass_p50_ms", 38.0), tpot.get("p50_ms"), tpot.get("pass_p50")),
        ("TPOT P90", tpot.get("official_p90_ms", 35.0), tpot.get("pass_p90_ms", 46.0), tpot.get("p90_ms"), tpot.get("pass_p90")),
    ]
    w, h = 760, 210
    pad_l, pad_r, pad_t, pad_b = 52, 20, 34, 38
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    max_v = max([50.0] + [float(x) for m in metrics for x in m[1:4] if x is not None])
    max_v = math.ceil(max_v / 10.0) * 10.0

    def y_of(v: float) -> float:
        return pad_t + plot_h * (1.0 - min(v, max_v) / max_v)

    lines = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="TPOT 基线对比图">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="8" fill="#ffffff"/>',
    ]
    for i in range(5):
        gv = max_v * i / 4.0
        gy = y_of(gv)
        lines.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="#e5e7eb" stroke-dasharray="3,3"/>')
        lines.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="10" fill="#6b7280">{gv:.0f}</text>')

    lx = pad_l
    for col, lbl in (("#94a3b8", "原厂基线"), ("#f59e0b", "达标上限 (×1.3)"), ("#10b981", "实测值 (红=超标)")):
        lines.append(f'<rect x="{lx}" y="10" width="10" height="10" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx + 14}" y="19" font-size="11" fill="#374151">{lbl}</text>')
        lx += 165

    group_w = plot_w / len(metrics)
    bar_w = 34.0
    for idx, (label, off, lim, act, ok) in enumerate(metrics):
        cx = pad_l + group_w * idx + group_w * 0.5
        vals = [(off, "#94a3b8"), (lim, "#f59e0b"), (act, "#10b981" if ok else "#ef4444")]
        start_x = cx - (bar_w * 3 + 12) / 2.0
        for s_idx, (val, col) in enumerate(vals):
            if val is None:
                continue
            bx = start_x + s_idx * (bar_w + 6)
            by = y_of(float(val))
            bh = max(1.0, pad_t + plot_h - by)
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="3" fill="{col}"/>')
            lines.append(f'<text x="{bx + bar_w / 2:.1f}" y="{by - 4:.1f}" text-anchor="middle" font-size="10" fill="#111827">{float(val):.1f}</text>')
        lines.append(f'<text x="{cx:.1f}" y="{h - 14}" text-anchor="middle" font-size="11" font-weight="600" fill="#111827">{label}</text>')

    lines.append("</svg>")
    return "\n".join(lines)


def _svg_radar_11_dimensions(dims: List[Dict[str, Any]]) -> str:
    """Doc-2-style 11-dimension compatibility radar chart (0-100%)."""
    if not dims:
        return ""
    w, h = 420, 340
    cx, cy, r_max = 210.0, 172.0, 102.0
    n = len(dims)
    lines = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="11维度兼容性雷达图">',
    ]
    # Concentric polygons (25%, 50%, 75%, 100%)
    for pct in (25, 50, 75, 100):
        rr = r_max * pct / 100.0
        pts = []
        for i in range(n):
            ang = -math.pi / 2.0 + 2.0 * math.pi * i / n
            pts.append(f"{cx + rr * math.cos(ang):.1f},{cy + rr * math.sin(ang):.1f}")
        lines.append(f'<polygon points="{" ".join(pts)}" fill="none" stroke="#e5e7eb" stroke-width="1"/>')
        lines.append(f'<text x="{cx + 4:.1f}" y="{cy - rr + 10:.1f}" font-size="9" fill="#9ca3af">{pct}%</text>')

    # Spokes & Labels
    data_pts = []
    for i, d in enumerate(dims):
        ang = -math.pi / 2.0 + 2.0 * math.pi * i / n
        x_end = cx + r_max * math.cos(ang)
        y_end = cy + r_max * math.sin(ang)
        lines.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x_end:.1f}" y2="{y_end:.1f}" stroke="#e5e7eb" stroke-width="1"/>')

        rate = float(d.get("pass_rate_pct") or 0.0)
        rr = r_max * max(0.0, min(100.0, rate)) / 100.0
        data_pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))

        lx = cx + (r_max + 26) * math.cos(ang)
        ly = cy + (r_max + 22) * math.sin(ang)
        anchor = "middle"
        if math.cos(ang) > 0.25:
            anchor = "start"
        elif math.cos(ang) < -0.25:
            anchor = "end"
        lines.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" font-size="10.5" fill="#111827" font-weight="500">{_esc(d["label"])}</text>'
        )
        lines.append(
            f'<text x="{lx:.1f}" y="{ly + 12:.1f}" text-anchor="{anchor}" font-size="9.5" fill="#059669">{rate:.0f}%</text>'
        )

    poly_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in data_pts)
    lines.append(f'<polygon points="{poly_str}" fill="rgba(16,185,129,0.20)" stroke="#15803d" stroke-width="2"/>')
    for x, y in data_pts:
        lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#15803d"/>')
    lines.append("</svg>")
    return "\n".join(lines)


def _svg_stress_curve(stress: Dict[str, Any]) -> str:
    levels = stress.get("levels") or []
    if not levels:
        return '<div class="empty-chart">本次未执行阶梯并发压测</div>'
    w, h = 760, 240
    pad_l, pad_r, pad_t, pad_b = 58, 58, 34, 40
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    max_tps = max([10.0] + [float(x.get("output_tps") or 0) for x in levels]) * 1.15
    xs = [pad_l + (plot_w * i / max(1, len(levels) - 1)) if len(levels) > 1 else (pad_l + plot_w / 2.0) for i in range(len(levels))]

    def y_tps(v: float) -> float:
        return pad_t + plot_h * (1.0 - min(v, max_tps) / max_tps)

    def y_pct(v: float) -> float:
        return pad_t + plot_h * (1.0 - max(0.0, min(100.0, v)) / 100.0)

    lines = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="并发吞吐与SLA利用率曲线">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="8" fill="#ffffff"/>',
    ]
    for i in range(5):
        gy = pad_t + plot_h * i / 4.0
        lines.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="#e5e7eb" stroke-dasharray="3,3"/>')
        lv = max_tps * (4 - i) / 4.0
        rv = 100.0 * (4 - i) / 4.0
        lines.append(f'<text x="{pad_l - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="10" fill="#2563eb">{lv:.0f}</text>')
        lines.append(f'<text x="{w - pad_r + 8}" y="{gy + 4:.1f}" text-anchor="start" font-size="10" fill="#059669">{rv:.0f}%</text>')

    # Legend
    lx = pad_l
    for col, lbl in (("#2563eb", "总输出 TPS (左轴)"), ("#0ea5e9", "SLA 有效 Goodput TPS (左轴)"), ("#10b981", "SLA 利用率 % (右轴)")):
        lines.append(f'<line x1="{lx}" y1="15" x2="{lx + 16}" y2="15" stroke="{col}" stroke-width="2.5"/>')
        lines.append(f'<text x="{lx + 21}" y="19" font-size="11" fill="#374151">{lbl}</text>')
        lx += 205

    pts_out = [(xs[i], y_tps(float(lv.get("output_tps") or 0))) for i, lv in enumerate(levels)]
    pts_gp = [(xs[i], y_tps(float(lv.get("sla_goodput_tps") or 0))) for i, lv in enumerate(levels)]
    pts_ut = [(xs[i], y_pct(float(lv.get("sla_utilization_pct") or 0))) for i, lv in enumerate(levels)]

    for pts, col, dash in ((pts_out, "#2563eb", ""), (pts_gp, "#0ea5e9", "5,3"), (pts_ut, "#10b981", "")):
        pstr = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        da = f' stroke-dasharray="{dash}"' if dash else ""
        if len(pts) > 1:
            lines.append(f'<polyline points="{pstr}" fill="none" stroke="{col}" stroke-width="2.2"{da}/>')
        for x, y in pts:
            lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{col}"/>')

    for i, lv in enumerate(levels):
        lines.append(f'<text x="{xs[i]:.1f}" y="{h - 14}" text-anchor="middle" font-size="11" font-weight="600" fill="#111827">c={lv["concurrency"]}</text>')

    lines.append("</svg>")
    return "\n".join(lines)


def _svg_host_monitor(monitor: Dict[str, Any]) -> str:
    samples = monitor.get("samples") or []
    if len(samples) < 2:
        return '<div class="empty-chart">采样点不足，详见下方统计表</div>'
    w, h = 760, 180
    pad_l, pad_r, pad_t, pad_b = 46, 20, 28, 30
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    max_t = max(1.0, float(samples[-1].get("t_rel_s") or 1.0))

    def pt_xy(t: float, pct: float) -> Tuple[float, float]:
        x = pad_l + plot_w * (t / max_t)
        y = pad_t + plot_h * (1.0 - max(0.0, min(100.0, pct)) / 100.0)
        return x, y

    lines = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="knl-pc 资源监控曲线">',
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="8" fill="#ffffff"/>',
    ]
    for pct in (0, 25, 50, 75, 100):
        gy = pad_t + plot_h * (1.0 - pct / 100.0)
        lines.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" stroke="#e5e7eb" stroke-dasharray="3,3"/>')
        lines.append(f'<text x="{pad_l - 6}" y="{gy + 3:.1f}" text-anchor="end" font-size="9.5" fill="#6b7280">{pct}%</text>')

    lines.append(f'<line x1="{pad_l}" y1="12" x2="{pad_l + 14}" y2="12" stroke="#2563eb" stroke-width="2"/>')
    lines.append(f'<text x="{pad_l + 18}" y="16" font-size="10.5" fill="#374151">CPU 使用率 (%)</text>')
    lines.append(f'<line x1="{pad_l + 140}" y1="12" x2="{pad_l + 154}" y2="12" stroke="#8b5cf6" stroke-width="2"/>')
    lines.append(f'<text x="{pad_l + 158}" y="16" font-size="10.5" fill="#374151">内存使用率 (%)</text>')

    cpu_pts = " ".join(f"{pt_xy(float(s['t_rel_s']), float(s['cpu_pct']))[0]:.1f},{pt_xy(float(s['t_rel_s']), float(s['cpu_pct']))[1]:.1f}" for s in samples)
    mem_pts = " ".join(f"{pt_xy(float(s['t_rel_s']), float(s['mem_pct']))[0]:.1f},{pt_xy(float(s['t_rel_s']), float(s['mem_pct']))[1]:.1f}" for s in samples)
    lines.append(f'<polyline points="{cpu_pts}" fill="none" stroke="#2563eb" stroke-width="1.8"/>')
    lines.append(f'<polyline points="{mem_pts}" fill="none" stroke="#8b5cf6" stroke-width="1.8"/>')
    lines.append(f'<text x="{pad_l}" y="{h - 8}" font-size="9.5" fill="#6b7280">0s</text>')
    lines.append(f'<text x="{w - pad_r}" y="{h - 8}" text-anchor="end" font-size="9.5" fill="#6b7280">{max_t:.0f}s</text>')
    lines.append("</svg>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Markdown Renderer (Exact Ordering: Executive -> Part 1 Vendor -> Part 2 Ours)
# ---------------------------------------------------------------------------

def render_markdown(run_data: Dict[str, Any]) -> str:
    meta = run_data.get("meta") or {}
    ev = run_data.get("evaluation") or {}
    protocols = run_data.get("protocols") or {}
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    stress_res = run_data.get("stress") or {}
    yuanji = run_data.get("yuanji_benchmark") or {}
    monitor = run_data.get("host_monitor") or {}
    cases = run_data.get("cases") or []
    profile = ev.get("defect_profile") or {}
    cnt_all = ev.get("counts_all") or {}
    cnt_doc2 = ev.get("counts_doc2") or {}
    plan = meta.get("execution_plan") or {}
    retest92_executed = bool(ev.get("retest92_executed", len([c for c in cases if c.get("source") == "doc2"]) >= 92))
    disabled_ext = ev.get("disabled_extended_modules") or []
    mode_label = plan.get("preset_label") or meta.get("tier") or "baseline"
    est_tok = plan.get("estimated_tokens_label")

    md: List[str] = []
    md.append(f"# Kimi K3.1 Pro API 综合验收与缺陷复测报告")
    md.append("")
    md.append("## 0. 执行总览（Executive Summary）")
    md.append("")
    md.append(f"- **总体准出结论**：`{ev.get('overall_verdict')}` — {ev.get('overall_label')}")
    md.append(f"- **验证模式 / 档位**：`{meta.get('tier')}`（{mode_label}）" + (f" · 预估 Token：`{est_tok}`" if est_tok else ""))
    md.append(f"- **测试对象（脱敏 Base URL）**：`{meta.get('base_url_masked')}`")
    md.append(f"- **请求模型 / 实际回显版本**：`{meta.get('model')}` / `{profile.get('observed_model_echoes')}`")
    md.append(f"- **采集时间 / 执行节点**：`{meta.get('started_at')}` ~ `{meta.get('finished_at')}` · `{meta.get('node_label', 'knl-pc')}`（压测机瓶颈判定：`{'存在瓶颈' if monitor.get('client_bottleneck_detected') else '无瓶颈'}`）")
    md.append(f"- **三协议探活状态**：Chat=`{(protocols.get('chat') or {}).get('status')}` (`{(protocols.get('chat') or {}).get('path')}`), Responses=`{(protocols.get('responses') or {}).get('status')}` (`{(protocols.get('responses') or {}).get('path')}`), Messages=`{(protocols.get('messages') or {}).get('status')}` (`{(protocols.get('messages') or {}).get('path')}`)")
    if retest92_executed:
        md.append(f"- **全量用例汇总**：已执行 `{cnt_all.get('executed', 0)}` / 定义 `{cnt_all.get('defined', 0)}`（通过 `{cnt_all.get('passed', 0)}` · 失败 `{cnt_all.get('failed', 0)}` · 观察 `{cnt_all.get('observed', 0)}` · 跳过 `{cnt_all.get('skipped', 0)}` · 阻塞 `{cnt_all.get('blocked', 0)}`）；其中 Doc 2 92 项复测通过 `{cnt_doc2.get('passed', 0)}/{cnt_doc2.get('executed', 0)}`。")
    else:
        md.append(f"- **文档一核心用例汇总**：已执行 `{cnt_all.get('executed', 0)}` / 定义 `{cnt_all.get('defined', 0)}`（通过 `{cnt_all.get('passed', 0)}` · 失败 `{cnt_all.get('failed', 0)}` · 观察 `{cnt_all.get('observed', 0)}` · 跳过 `{cnt_all.get('skipped', 0)}` · 阻塞 `{cnt_all.get('blocked', 0)}`），覆盖 Doc 1 兼容性 `{ev.get('compat_14_covered', 0)}/14` 项（未开启 92 项扩展复测，可通过 `--with-retest92` 或 `--all` 开启）。")
    md.append("")

    # === PART 1: VENDOR BASELINE (TOP / 置顶) ===
    md.append("---")
    md.append("## 第一部分：供应商自测基线标准验收（对方要求）")
    md.append("")
    md.append("### 1.1 自测 Checklist 4 项准出关口")
    md.append("")
    md.append("| # | 检查项 | 通过标准 | 状态 | 实测说明 |")
    md.append("|---|---|---|---|---|")
    for item in ev.get("checklist_4") or []:
        md.append(f"| {item['id']} | {item['name']} | {item['standard']} | **{item['status']}** | {item['detail']} |")
    md.append("")

    md.append("### 1.2 TTFT 分档冷请求基线达标对比")
    md.append("")
    if ttft_tpot.get("executed"):
        md.append("| 输入长度区间 | 样本(成功/请求) | 原厂 avg | 达标上限 avg (≤×1.3) | 实测 avg | avg 偏差 | 原厂 P90 | 达标上限 P90 (≤×1.5) | 实测 P90 | 结论 |")
        md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|:---:|")
        for b in ttft_tpot.get("buckets") or []:
            diff_s = f"{b['avg_vs_official_pct']:+.1f}%" if b.get("avg_vs_official_pct") is not None else "—"
            md.append(
                f"| {b['label']} | {b['samples_succeeded']}/{b['samples_requested']} | {b['official_avg_ms']:.0f} ms | "
                f"≤ {b['pass_avg_ms']:.0f} ms | {_fmt_ms(b.get('actual_avg_ms'))} | {diff_s} | "
                f"{b['official_p90_ms']:.0f} ms | ≤ {b['pass_p90_ms']:.0f} ms | {_fmt_ms(b.get('actual_p90_ms'))} | "
                f"**{'PASS' if b.get('passed') else 'FAIL'}** |"
            )
    else:
        md.append("> 未执行 TTFT 分档测试（按规范缺证据不计入通过）。")
    md.append("")

    md.append("### 1.3 TPOT 基线达标对比")
    md.append("")
    tpot = ttft_tpot.get("tpot") or {}
    if tpot.get("executed"):
        md.append("| 指标 | 原厂基线 | 达标线 (≤×1.3) | 实测值 | 结论 |")
        md.append("|---|---:|---:|---:|:---:|")
        md.append(f"| TPOT avg | 25 ms | ≤ 33 ms | {_fmt_ms(tpot.get('avg_ms'))} | **{'PASS' if tpot.get('pass_avg') else 'FAIL'}** |")
        md.append(f"| TPOT P50 | 29 ms | ≤ 38 ms | {_fmt_ms(tpot.get('p50_ms'))} | **{'PASS' if tpot.get('pass_p50') else 'FAIL'}** |")
        md.append(f"| TPOT P90 | 35 ms | ≤ 46 ms | {_fmt_ms(tpot.get('p90_ms'))} | **{'PASS' if tpot.get('pass_p90') else 'FAIL'}** |")
    else:
        md.append("> 未执行 TPOT 采样。")
    md.append("")

    md.append("### 1.4 缓存命中率与 TTL（70k Warm → 30s → Probe）实测核验")
    md.append("")
    if cache_res.get("executed"):
        md.append(f"- **状态**：**{'PASS' if cache_res.get('passed') else 'FAIL'}** — {cache_res.get('reason')}")
        md.append(f"- **Warm**：HTTP `{cache_res.get('warm_http')}`, `prompt_tokens={cache_res.get('warm_prompt_tokens')}`, `cache_write_tokens={cache_res.get('warm_cache_write_tokens')}`, `TTFT={_fmt_ms(cache_res.get('warm_ttft_ms'))}`")
        md.append(f"- **间隔等待**：`{cache_res.get('wait_seconds')}s`（规范要求 TTL ≥ 30s）")
        md.append(f"- **Probe**：HTTP `{cache_res.get('probe_http')}`, `prompt_tokens={cache_res.get('probe_prompt_tokens')}`, `cached_tokens={cache_res.get('probe_cached_tokens')}`, 命中率 `{cache_res.get('hit_rate_pct')}%`（原厂 `89.4%`，要求 `≥ 85%` 且与原厂差 `≤ 5%`），`TTFT={_fmt_ms(cache_res.get('probe_ttft_ms'))}`（加速 `{cache_res.get('ttft_speedup_x') or '—'}x`）")
    else:
        md.append("> 未执行缓存验证（缺证据不算通过）。")
    md.append("")

    md.append("### 1.5 功能兼容性 14 项逐项验收表（功能达标与兼容性对齐分别给结论）")
    md.append("")
    md.append("| # | 检查项 | 功能达标结论 | 兼容性对齐结论 | Chat | Responses | Messages | 统计与说明 |")
    md.append("|---|---|---|---|:---:|:---:|:---:|---|")
    for g in ev.get("compat_14") or []:
        pc = g.get("protocol_coverage") or {}
        md.append(
            f"| {g['id']} | {g['name']} | **{g['functional_verdict']}** | **{g['compatibility_verdict']}** | "
            f"{pc.get('chat', '—')} | {pc.get('responses', '—')} | {pc.get('messages', '—')} | {g['note']} |"
        )
    md.append("")

    md.append("### 1.6 效果要求（arxivmath 基线）")
    md.append("")
    arx = ev.get("arxivmath") or {}
    md.append(f"- **数据集**：`arxivmath`（原厂分数 `64.7959`，达标线 `≥ 61.5561` / 差异 ≤ 5%）")
    md.append(f"- **状态**：**{arx.get('verdict_label')}** — {arx.get('reason')}")
    md.append("")

    # === PART 2: OUR EXTENDED DATA (BOTTOM / 置后) ===
    md.append("---")
    md.append("## 第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据）")
    md.append("")
    if disabled_ext:
        md.append("> **扩展模块开关说明**：当前验证模式为 `" + str(meta.get("tier", "baseline")) + "`，以下我方可选扩展模块本次**未开启**（不影响文档一基线验收结论）：")
        for m in disabled_ext:
            md.append(f"> - **{m['name']}**（未开启）→ 开启参数：`{m['enable_flag']}`")
        md.append("> - 如需一键验证全部内容（文档一基线 + 92 项复测 + 阶梯并发压测），请追加 `--all`（或 `--tier full`）。")
        md.append("")
    md.append("### 2.1 整体性能、KPI、并发利用率与屋顶分析")
    md.append("")
    if stress_res.get("executed"):
        rf = stress_res.get("roofline") or {}
        md.append(f"- **峰值原始输出吞吐**：`{rf.get('peak_raw_output_tps')} tok/s` | **峰值 SLA 有效 Goodput**：`{rf.get('peak_sla_goodput_tps')} tok/s`（最佳并发 `c={rf.get('optimal_concurrency')}`） | **并发拐点**：`{rf.get('knee_concurrency') or '未触发'}`")
        md.append("")
        md.append("| 并发(c) | 请求数 | 成功率 | 429率 | 5xx率 | 输出 TPS | 总 TPS | RPM | TTFT avg/P90 | TPOT avg/P90 | SLA 利用率 | SLA Goodput TPS | 缓存命中率 |")
        md.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for lv in stress_res.get("levels") or []:
            md.append(
                f"| {lv['concurrency']} | {lv['total_requests']} | {lv['success_rate_pct']}% | {lv['rate_429_pct']}% | {lv['rate_5xx_pct']}% | "
                f"{lv['output_tps']} | {lv['total_tps']} | {lv['rpm']} | {_fmt_ms(lv.get('ttft_avg_ms'))} / {_fmt_ms(lv.get('ttft_p90_ms'))} | "
                f"{_fmt_ms(lv.get('tpot_avg_ms'))} / {_fmt_ms(lv.get('tpot_p90_ms'))} | **{lv['sla_utilization_pct']}%** | {lv['sla_goodput_tps']} | "
                f"{(str(lv['cache_hit_pct']) + '%') if lv.get('cache_hit_pct') is not None else '—'} |"
            )
    else:
        md.append("> 本次运行未开启阶梯并发 SLA 压测（可通过 `--with-stress` / `--stress-concurrency 1,4,8` 或 `--all` 开启）。")
    md.append("")

    if yuanji.get("available"):
        yo = yuanji.get("overall") or {}
        md.append(f"#### `yuanji-sla-benchmark` 融合 SLA 压测数据（来源：`{yuanji.get('source_path')}`）")
        md.append("")
        md.append(f"- 总请求 `{yo.get('total_requests')}`，成功率 `{yo.get('success_rate_pct')}%`，SLA 验收 `{'PASS' if yo.get('sla_pass') else 'FAIL'}`")
        md.append("")
        md.append("| 档位 | 并发 | 成功率 | TTFT avg | TTFT P90 | ITL P50 | Output TPS | Cache Hit | SLA |")
        md.append("|---|---:|---:|---:|---:|---:|---:|---:|:---:|")
        for r in yuanji.get("results") or []:
            md.append(
                f"| {r.get('bucket')} | {r.get('parallel')} | {r.get('success_rate_pct')}% | {_fmt_ms(r.get('ttft_avg_ms'))} | "
                f"{_fmt_ms(r.get('ttft_p90_ms'))} | {_fmt_ms(r.get('itl_p50_ms'))} | {r.get('output_tps')} | "
                f"{(str(r['cache_hit_pct']) + '%') if r.get('cache_hit_pct') is not None else '—'} | {'PASS' if r.get('sla_pass') else 'FAIL'} |"
            )
        md.append("")

    if retest92_executed:
        md.append("### 2.2 92+ 项全维度缺陷复测报告")
        md.append("")
        md.append(f"- **Doc 2 92 项核心套件**：通过 `{cnt_doc2.get('passed', 0)}` · 失败 `{cnt_doc2.get('failed', 0)}` · 观察 `{cnt_doc2.get('observed', 0)}` · 跳过 `{cnt_doc2.get('skipped', 0)}` · 阻塞 `{cnt_doc2.get('blocked', 0)}`")
        md.append(f"- **11 维度兼容性统计**：" + " | ".join(f"{d['label']}: {d['pass_rate_pct']}%" for d in (ev.get("dimensions_doc2") or [])))
    else:
        md.append("### 2.2 已执行 Doc 1 核心兼容性用例明细（92 项扩展复测未开启）")
        md.append("")
        md.append(f"> 本次运行未开启 Doc 2 完整 92 项缺陷复测（可通过 `--with-retest92` 或 `--all` 开启）；下方展示本次实际执行的 **{len(cases)} 项** Doc 1 核心兼容性用例明细。")
    md.append("")
    if cases:
        md.append("| ID | 用例名称 | 协议 | 维度 | 等级 | 结果 | HTTP | E2E | TTFT | TPOT | 输出 Tok | 诊断备注 |")
        md.append("|---|---|---|---|---|:---:|---:|---:|---:|---:|---:|---|")
        for c in cases:
            md.append(
                f"| {c['case_id']} | {c['name']} | {c['protocol']} | {c['dimension']} | {c['level']} | **{c['status']}** | "
                f"{c.get('http_status') or '—'} | {_fmt_ms(c.get('e2e_ms'))} | {_fmt_ms(c.get('ttft_ms'))} | "
                f"{_fmt_ms(c.get('tpot_ms'))} | {c.get('output_tokens') if c.get('output_tokens') is not None else '—'} | "
                f"{str(c.get('diagnosis') or '').replace('|', '/')} |"
            )
    else:
        md.append("> 本次模式未执行功能兼容性用例（仅性能/缓存模式，可使用 `--tier baseline` / `--tier compat-only` / `--all` 开启）。")
    md.append("")

    md.append("### 2.3 模型能力边界与版本缺陷画像")
    md.append("")
    dc = profile.get("defect_counts") or {}
    think_st = profile.get("permanent_thinking_status") or ("verified" if profile.get("permanent_thinking_verified") else "failed")
    think_lbl = {"verified": "已验证", "not_run": "未执行", "failed": "未通过"}.get(think_st, think_st)
    md.append(f"- **防降配与真实性核验**：Model 回显一致=`{profile.get('model_echo_consistent')}` | 常驻思考验证=`{think_lbl}` | 疑似静默忽略固定参数=`{profile.get('silent_param_ignore_count')}` 项 | 缓存真实性=`{profile.get('cache_authenticity')}`")
    md.append(f"- **缺陷分级统计**：P0 阻断 `{dc.get('P0', 0)}` · P1 缺陷 `{dc.get('P1', 0)}` · P2 观察 `{dc.get('P2', 0)}`")
    md.append("")
    if profile.get("defects"):
        md.append("| 级别 | 类别 | 问题摘要 | 详情 | 修复建议 |")
        md.append("|:---:|---|---|---|---|")
        for d in profile["defects"]:
            md.append(f"| **{d['severity']}** | {d['category']} | {d['title']} | {d['detail']} | {d['suggestion']} |")
    else:
        md.append("> 未发现 P0/P1/P2 级缺陷。")
    md.append("")

    md.append("### 2.4 可观测性、脱敏复现证据与 `knl-pc` 监控证明")
    md.append("")
    md.append(f"- **追踪请求 ID 位置统计**：`{ev.get('request_id_locations') or '未采集到'}`")
    mstats = monitor.get("stats") or {}
    if mstats:
        md.append(
            f"- **`{monitor.get('node', 'knl-pc')}` 主机监控（{monitor.get('cpu_cores')} cores, 采样 {monitor.get('sample_count')} 点, 耗时 {monitor.get('duration_s')}s）**："
            f"CPU 均值/峰值 `{mstats['cpu_pct']['avg']}% / {mstats['cpu_pct']['max']}%`；"
            f"内存均值/峰值 `{mstats['mem_pct']['avg']}% / {mstats['mem_pct']['max']}%`；"
            f"Load1m 峰值 `{mstats['load_1m']['max']}`；"
            f"网络 RX/TX 峰值 `{mstats['net_rx_kbps']['max']} / {mstats['net_tx_kbps']['max']} KB/s`；"
            f"压测机瓶颈：`{'是' if monitor.get('client_bottleneck_detected') else '否（零客户端瓶颈）'}`"
        )
    failed_samples = [c for c in cases if c.get("status") in ("failed", "blocked")][:15]
    if failed_samples:
        md.append("")
        md.append("#### 失败/阻塞用例脱敏复现摘要（前 15 条）")
        for c in failed_samples:
            md.append(f"- **`{c['case_id']}` ({c['name']})**：HTTP `{c.get('http_status')}`, ReqID=`{c.get('request_ids')}`, 诊断：`{c.get('diagnosis')}`")
    md.append("")
    return "\n".join(md)


# ---------------------------------------------------------------------------
# Enterprise HTML Renderer (Doc-2 Aesthetic + Part 1 First / Part 2 Last)
# ---------------------------------------------------------------------------

def render_html(run_data: Dict[str, Any]) -> str:
    meta = run_data.get("meta") or {}
    ev = run_data.get("evaluation") or {}
    protocols = run_data.get("protocols") or {}
    ttft_tpot = run_data.get("ttft_tpot") or {}
    cache_res = run_data.get("cache") or {}
    stress_res = run_data.get("stress") or {}
    yuanji = run_data.get("yuanji_benchmark") or {}
    monitor = run_data.get("host_monitor") or {}
    cases = run_data.get("cases") or []
    profile = ev.get("defect_profile") or {}
    cnt_all = ev.get("counts_all") or {}
    cnt_doc2 = ev.get("counts_doc2") or {}
    dc = profile.get("defect_counts") or {}
    plan = meta.get("execution_plan") or {}
    retest92_executed = bool(ev.get("retest92_executed", len([c for c in cases if c.get("source") == "doc2"]) >= 92))
    disabled_ext = ev.get("disabled_extended_modules") or []
    mode_label = plan.get("preset_label") or meta.get("tier") or "baseline"
    est_tok = plan.get("estimated_tokens_label") or ""
    think_st = profile.get("permanent_thinking_status") or ("verified" if profile.get("permanent_thinking_verified") else "failed")
    think_lbl = {"verified": "已验证", "not_run": "未执行", "failed": "未通过"}.get(think_st, think_st)

    # Status tiles: 92-tile Doc 2 grid when retest92 is enabled; otherwise executed Doc 1 core tiles
    doc2_cases = [c for c in cases if c.get("source") == "doc2"]
    tile_source = doc2_cases if retest92_executed else cases
    tile_html_list = []
    for c in tile_source:
        st = c.get("status", "skipped")
        cls = {
            "passed": "tile-pass",
            "failed": "tile-fail",
            "observed": "tile-warn",
            "blocked": "tile-block",
        }.get(st, "tile-skip")
        title = f"{c['case_id']} {c['name']} [{st}] HTTP={c.get('http_status') or '-'}"
        tile_html_list.append(f'<span class="case-tile {cls}" title="{_esc(title)}"></span>')
    tiles_html = "".join(tile_html_list)

    # Checklist rows
    checklist_rows = []
    for item in ev.get("checklist_4") or []:
        checklist_rows.append(
            f"<tr><td>{item['id']}</td><td class='fw600'>{_esc(item['name'])}</td><td>{_esc(item['standard'])}</td>"
            f"<td>{_badge_html(item['status'])}</td><td>{_esc(item['detail'])}</td></tr>"
        )

    # TTFT rows
    ttft_rows = []
    for b in ttft_tpot.get("buckets") or []:
        diff_s = f"{b['avg_vs_official_pct']:+.1f}%" if b.get("avg_vs_official_pct") is not None else "—"
        ttft_rows.append(
            f"<tr><td class='fw600'>{_esc(b['label'])}</td><td class='num'>{b['samples_succeeded']}/{b['samples_requested']}</td>"
            f"<td class='num'>{b['official_avg_ms']:.0f} ms</td><td class='num'>≤ {b['pass_avg_ms']:.0f} ms</td>"
            f"<td class='num fw600'>{_fmt_ms(b.get('actual_avg_ms'))}</td><td class='num'>{_esc(diff_s)}</td>"
            f"<td class='num'>{b['official_p90_ms']:.0f} ms</td><td class='num'>≤ {b['pass_p90_ms']:.0f} ms</td>"
            f"<td class='num'>{_fmt_ms(b.get('actual_p90_ms'))}</td><td>{_badge_html('PASS' if b.get('passed') else 'FAIL')}</td></tr>"
        )

    # TPOT rows
    tpot = ttft_tpot.get("tpot") or {}
    tpot_rows = ""
    if tpot.get("executed"):
        tpot_rows = (
            f"<tr><td class='fw600'>TPOT avg</td><td class='num'>25 ms</td><td class='num'>≤ 33 ms</td><td class='num fw600'>{_fmt_ms(tpot.get('avg_ms'))}</td><td>{_badge_html('PASS' if tpot.get('pass_avg') else 'FAIL')}</td></tr>"
            f"<tr><td class='fw600'>TPOT P50</td><td class='num'>29 ms</td><td class='num'>≤ 38 ms</td><td class='num fw600'>{_fmt_ms(tpot.get('p50_ms'))}</td><td>{_badge_html('PASS' if tpot.get('pass_p50') else 'FAIL')}</td></tr>"
            f"<tr><td class='fw600'>TPOT P90</td><td class='num'>35 ms</td><td class='num'>≤ 46 ms</td><td class='num fw600'>{_fmt_ms(tpot.get('p90_ms'))}</td><td>{_badge_html('PASS' if tpot.get('pass_p90') else 'FAIL')}</td></tr>"
        )

    # Compat 14 rows
    compat_rows = []
    for g in ev.get("compat_14") or []:
        pc = g.get("protocol_coverage") or {}
        compat_rows.append(
            f"<tr><td>{g['id']}</td><td class='fw600'>{_esc(g['name'])}</td>"
            f"<td>{_badge_html(g['functional_verdict'])}</td><td>{_badge_html(g['compatibility_verdict'])}</td>"
            f"<td class='num'>{_esc(pc.get('chat', '—'))}</td><td class='num'>{_esc(pc.get('responses', '—'))}</td><td class='num'>{_esc(pc.get('messages', '—'))}</td>"
            f"<td class='small-cell'>{_esc(g['note'])}</td></tr>"
        )

    # Stress rows
    stress_rows = []
    for lv in stress_res.get("levels") or []:
        stress_rows.append(
            f"<tr><td class='num fw600'>c={lv['concurrency']}</td><td class='num'>{lv['total_requests']}</td>"
            f"<td class='num'>{lv['success_rate_pct']}%</td><td class='num'>{lv['rate_429_pct']}%</td><td class='num'>{lv['rate_5xx_pct']}%</td>"
            f"<td class='num fw600'>{lv['output_tps']}</td><td class='num'>{lv['total_tps']}</td><td class='num'>{lv['rpm']}</td>"
            f"<td class='num'>{_fmt_ms(lv.get('ttft_avg_ms'))} / {_fmt_ms(lv.get('ttft_p90_ms'))}</td>"
            f"<td class='num'>{_fmt_ms(lv.get('tpot_avg_ms'))} / {_fmt_ms(lv.get('tpot_p90_ms'))}</td>"
            f"<td class='num fw600'>{lv['sla_utilization_pct']}%</td><td class='num'>{lv['sla_goodput_tps']}</td>"
            f"<td class='num'>{(str(lv['cache_hit_pct']) + '%') if lv.get('cache_hit_pct') is not None else '—'}</td></tr>"
        )

    # Yuanji rows
    yuanji_section = ""
    if yuanji.get("available"):
        yr = []
        for r in yuanji.get("results") or []:
            yr.append(
                f"<tr><td>{_esc(r.get('bucket'))}</td><td class='num'>{r.get('parallel')}</td><td class='num'>{r.get('success_rate_pct')}%</td>"
                f"<td class='num'>{_fmt_ms(r.get('ttft_avg_ms'))}</td><td class='num'>{_fmt_ms(r.get('ttft_p90_ms'))}</td>"
                f"<td class='num'>{_fmt_ms(r.get('itl_p50_ms'))}</td><td class='num'>{r.get('output_tps')}</td>"
                f"<td class='num'>{(str(r['cache_hit_pct']) + '%') if r.get('cache_hit_pct') is not None else '—'}</td>"
                f"<td>{_badge_html('PASS' if r.get('sla_pass') else 'FAIL')}</td></tr>"
            )
        yo = yuanji.get("overall") or {}
        yuanji_section = f"""
        <div class="subcard">
          <h4>yuanji-sla-benchmark 融合压测明细（来源：{_esc(yuanji.get('source_path'))} · 总请求 {yo.get('total_requests')} · 成功率 {yo.get('success_rate_pct')}%）</h4>
          <table class="data-table">
            <thead><tr><th>档位</th><th>并发</th><th>成功率</th><th>TTFT avg</th><th>TTFT P90</th><th>ITL P50</th><th>Output TPS</th><th>Cache Hit</th><th>SLA</th></tr></thead>
            <tbody>{"".join(yr)}</tbody>
          </table>
        </div>"""

    # All 92+ case detail rows
    case_rows = []
    for c in cases:
        st_label = {"passed": "通过", "failed": "失败", "observed": "观察", "skipped": "跳过", "blocked": "阻塞"}.get(c["status"], c["status"])
        case_rows.append(
            f"<tr><td class='mono nowrap'>{_esc(c['case_id'])}</td><td class='case-name'>{_esc(c['name'])}</td>"
            f"<td class='mono nowrap'>{_esc(c['protocol'])}</td><td class='mono nowrap'>{_esc(c['dimension'])}</td>"
            f"<td class='nowrap'>{_esc(c['level'])}</td><td>{_badge_html(c['status'], st_label)}</td>"
            f"<td class='num'>{c.get('http_status') or '—'}</td><td class='num'>{_fmt_ms(c.get('e2e_ms'))}</td>"
            f"<td class='num'>{_fmt_ms(c.get('ttft_ms'))}</td><td class='num'>{_fmt_ms(c.get('tpot_ms'))}</td>"
            f"<td class='num'>{c.get('output_tokens') if c.get('output_tokens') is not None else '—'}</td>"
            f"<td class='small-cell'>{_esc(c.get('diagnosis') or '')}</td></tr>"
        )

    # Defect rows
    defect_rows = []
    for d in profile.get("defects") or []:
        defect_rows.append(
            f"<tr><td>{_badge_html(d['severity'])}</td><td class='fw600'>{_esc(d['category'])}</td>"
            f"<td>{_esc(d['title'])}</td><td class='small-cell'>{_esc(d['detail'])}</td><td class='small-cell'>{_esc(d['suggestion'])}</td></tr>"
        )
    if not defect_rows:
        defect_rows.append('<tr><td colspan="5" style="text-align:center;color:#059669;font-weight:600;">未发现任何 P0 / P1 / P2 级缺陷</td></tr>')

    # Known differences rows
    kd_rows = "".join(
        f"<tr><td class='mono'>{_esc(k['id'])}</td><td>{_esc(k['protocol'])}</td><td>{_esc(k['scope'])}</td><td class='small-cell'>{_esc(k['description'])}</td></tr>"
        for k in (profile.get("known_differences") or [])
    )

    # Failed sample sanitized evidence
    failed_samples = [c for c in cases if c.get("status") in ("failed", "blocked")][:12]
    ev_rows = "".join(
        f"<tr><td class='mono'>{_esc(c['case_id'])}</td><td>{_esc(c['name'])}</td><td class='num'>{c.get('http_status') or '—'}</td>"
        f"<td class='mono small-cell'>{_esc(', '.join(x['location'] + '=' + x['value'][:16] for x in (c.get('request_ids') or [])) or '—')}</td>"
        f"<td class='small-cell'>{_esc(c.get('diagnosis') or '')}</td></tr>"
        for c in failed_samples
    )

    # Host monitor stats table
    mstats = monitor.get("stats") or {}
    mon_table = ""
    if mstats:
        mon_table = f"""
        <table class="data-table">
          <thead><tr><th>监控指标（节点：{_esc(monitor.get('node', 'knl-pc'))} · {monitor.get('cpu_cores', '?')} Cores）</th><th>最小值</th><th>均值</th><th>峰值</th><th>瓶颈判定</th></tr></thead>
          <tbody>
            <tr><td class="fw600">CPU 使用率</td><td class="num">{mstats['cpu_pct']['min']}%</td><td class="num">{mstats['cpu_pct']['avg']}%</td><td class="num">{mstats['cpu_pct']['max']}%</td><td>{_badge_html('PASS' if mstats['cpu_pct']['avg'] <= 85 else 'FAIL', '正常' if mstats['cpu_pct']['avg'] <= 85 else '偏高')}</td></tr>
            <tr><td class="fw600">内存使用率 (总 {mstats.get('mem_total_mb', 0):.0f} MB)</td><td class="num">{mstats['mem_pct']['min']}%</td><td class="num">{mstats['mem_pct']['avg']}%</td><td class="num">{mstats['mem_pct']['max']}%</td><td>{_badge_html('PASS' if mstats['mem_pct']['max'] <= 95 else 'FAIL', '正常' if mstats['mem_pct']['max'] <= 95 else '偏高')}</td></tr>
            <tr><td class="fw600">系统负载 Load (1m)</td><td class="num">{mstats['load_1m']['min']}</td><td class="num">{mstats['load_1m']['avg']}</td><td class="num">{mstats['load_1m']['max']}</td><td>{_badge_html('PASS' if not monitor.get('client_bottleneck_detected') else 'FAIL', '无瓶颈' if not monitor.get('client_bottleneck_detected') else '存在瓶颈')}</td></tr>
            <tr><td class="fw600">网络接收 / 发送速率 (KB/s)</td><td class="num">{mstats['net_rx_kbps']['min']} / {mstats['net_tx_kbps']['min']}</td><td class="num">{mstats['net_rx_kbps']['avg']} / {mstats['net_tx_kbps']['avg']}</td><td class="num">{mstats['net_rx_kbps']['max']} / {mstats['net_tx_kbps']['max']}</td><td>{_badge_html('PASS', '正常')}</td></tr>
            <tr><td class="fw600">进程打开文件描述符 (FD)</td><td class="num">{int(mstats['open_fds']['min'])}</td><td class="num">{mstats['open_fds']['avg']:.1f}</td><td class="num">{int(mstats['open_fds']['max'])}</td><td>{_badge_html('PASS', '正常')}</td></tr>
          </tbody>
        </table>"""

    arx = ev.get("arxivmath") or {}
    rf = stress_res.get("roofline") or {}

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Kimi K3.1 Pro API 综合验收与缺陷复测报告</title>
<style>
  :root {{
    --bg: #f8fafc; --card: #ffffff; --border: #e5e7eb; --text: #111827; --muted: #6b7280;
    --green-bg: #ecfdf5; --green-fg: #15803d; --green-bd: #86efac;
    --red-bg: #fef2f2; --red-fg: #b91c1c; --red-bd: #fca5a5;
    --amber-bg: #fffbeb; --amber-fg: #b45309; --amber-bd: #fcd34d;
    --slate-bg: #f1f5f9; --slate-fg: #475569; --slate-bd: #cbd5e1;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    font-size: 13px; line-height: 1.55;
  }}
  .container {{ max-width: 1120px; margin: 0 auto; }}
  .header-row {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 4px 0; font-size: 24px; font-weight: 700; letter-spacing: -0.02em; }}
  .subtitle {{ color: var(--muted); font-size: 12.5px; }}
  .part-banner {{
    margin: 26px 0 14px 0; padding: 12px 16px; border-radius: 10px;
    border-left: 5px solid #15803d; background: #ffffff; box-shadow: 0 1px 2px rgba(0,0,0,.04);
  }}
  .part-banner.part2 {{ border-left-color: #2563eb; }}
  .part-banner h2 {{ margin: 0; font-size: 17px; font-weight: 700; }}
  .part-banner p {{ margin: 4px 0 0 0; font-size: 12px; color: var(--muted); }}
  .card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 16px 18px; margin-bottom: 16px; page-break-inside: avoid;
  }}
  .card-breakable {{
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 16px 18px; margin-bottom: 16px;
  }}
  .card h3, .card-breakable h3 {{ margin: 0 0 12px 0; font-size: 14.5px; font-weight: 700; display: flex; justify-content: space-between; align-items: center; }}
  .subcard {{ margin-top: 14px; padding-top: 12px; border-top: 1px dashed var(--border); }}
  .subcard h4 {{ margin: 0 0 8px 0; font-size: 13px; color: #374151; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 14px; }}
  .kpi-box {{ background: #f8fafc; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; }}
  .kpi-label {{ font-size: 11.5px; color: var(--muted); margin-bottom: 4px; }}
  .kpi-val {{ font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .kpi-sub {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}
  .meta-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px 18px; font-size: 12.5px; }}
  .meta-item span.k {{ color: var(--muted); margin-right: 6px; }}
  .pill {{
    display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 11.5px;
    font-weight: 600; border: 1px solid transparent; white-space: nowrap;
  }}
  .pill-pass {{ background: var(--green-bg); color: var(--green-fg); border-color: var(--green-bd); }}
  .pill-fail {{ background: var(--red-bg); color: var(--red-fg); border-color: var(--red-bd); }}
  .pill-warn {{ background: var(--amber-bg); color: var(--amber-fg); border-color: var(--amber-bd); }}
  .pill-block {{ background: #fef3c7; color: #92400e; border-color: #f59e0b; }}
  .pill-neutral {{ background: var(--slate-bg); color: var(--slate-fg); border-color: var(--slate-bd); }}
  .data-table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  .data-table th, .data-table td {{ border-bottom: 1px solid var(--border); padding: 7px 8px; text-align: left; vertical-align: top; }}
  .data-table th {{ background: #f9fafb; color: #374151; font-weight: 600; font-size: 11.5px; white-space: nowrap; }}
  .data-table tr:last-child td {{ border-bottom: none; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px; }}
  .nowrap {{ white-space: nowrap; }}
  .fw600 {{ font-weight: 600; }}
  .small-cell {{ font-size: 11.5px; color: #4b5563; max-width: 320px; word-break: break-word; }}
  .case-name {{ max-width: 280px; word-break: break-word; }}
  .doc2-split {{ display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 18px; align-items: center; }}
  .tile-legend {{ display: flex; gap: 14px; font-size: 11.5px; color: var(--muted); margin: 10px 0 8px 0; }}
  .tile-legend i {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 4px; vertical-align: -1px; }}
  .tile-grid {{ display: flex; flex-wrap: wrap; gap: 4px; }}
  .case-tile {{ display: inline-block; width: 16px; height: 16px; border-radius: 3px; }}
  .tile-pass {{ background: #15803d; }}
  .tile-fail {{ background: #dc2626; }}
  .tile-warn {{ background: #d97706; }}
  .tile-block {{ background: #7c3aed; }}
  .tile-skip {{ background: #cbd5e1; }}
  .empty-chart {{ padding: 20px; text-align: center; color: var(--muted); background: #f9fafb; border-radius: 8px; }}
  .info-callout {{
    background: #f0f9ff; border: 1px solid #bae6fd; border-left: 4px solid #0284c7;
    border-radius: 8px; padding: 12px 15px; margin-bottom: 14px; font-size: 12px; color: #0c4a6e;
  }}
  .info-callout ul {{ margin: 6px 0 0 18px; padding: 0; }}
  .info-callout li {{ margin: 2px 0; }}
  @page {{ margin: 10mm; }}
  @media print {{
    body {{ background: #ffffff; padding: 10px; font-size: 11.5px; }}
    .card {{ box-shadow: none; }}
    .part-banner {{ break-after: avoid; }}
    thead {{ display: table-header-group; }}
    tr {{ break-inside: avoid; }}
  }}
</style>
</head>
<body>
<div class="container">

  <!-- 0. 顶部执行总览 -->
  <div class="header-row">
    <div>
      <h1>Kimi K3.1 Pro API 综合验收与缺陷复测报告</h1>
      <div class="subtitle">生成时间：{_esc(meta.get('finished_at'))} · 执行节点：{_esc(meta.get('node_label', 'knl-pc'))} · 报告顺序：对方自测基线标准（置顶） → 我方扩展压测与 92+ 缺陷复测（置后）</div>
    </div>
    <div>{_badge_html(ev.get('overall_verdict', ''), ev.get('overall_label', ''))}</div>
  </div>

  <div class="card">
    <h3>执行总览（Executive Summary）</h3>
    <div class="kpi-grid">
      <div class="kpi-box">
        <div class="kpi-label">Checklist 4 项准出</div>
        <div class="kpi-val">{sum(1 for x in (ev.get('checklist_4') or []) if x['status'] == 'PASS')} / 4</div>
        <div class="kpi-sub">供应商自测强制关口</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-label">{'Doc 2 92 项复测通过' if retest92_executed else 'Doc 1 核心兼容性通过'}</div>
        <div class="kpi-val">{cnt_doc2.get('passed', 0) if retest92_executed else cnt_all.get('passed', 0)} / {cnt_doc2.get('executed', 0) if retest92_executed else cnt_all.get('executed', 0)}</div>
        <div class="kpi-sub">{f"失败 {cnt_doc2.get('failed', 0)} · 观察 {cnt_doc2.get('observed', 0)} · 阻塞 {cnt_doc2.get('blocked', 0)}" if retest92_executed else f"失败 {cnt_all.get('failed', 0)} · 观察 {cnt_all.get('observed', 0)} · 92项未开启"}</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-label">{'全量用例（含多协议扩展）' if retest92_executed else 'Doc 1 14 项兼容性覆盖'}</div>
        <div class="kpi-val">{f"{cnt_all.get('passed', 0)} / {cnt_all.get('executed', 0)}" if retest92_executed else f"{ev.get('compat_14_covered', 0)} / 14"}</div>
        <div class="kpi-sub">{f"定义 {cnt_all.get('defined', 0)} · 跳过 {cnt_all.get('skipped', 0)}" if retest92_executed else f"模式：{_esc(meta.get('tier', 'baseline'))}（--all 可开全量）"}</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-label">分级缺陷 (P0 / P1 / P2)</div>
        <div class="kpi-val">{dc.get('P0', 0)} / {dc.get('P1', 0)} / {dc.get('P2', 0)}</div>
        <div class="kpi-sub">压测机瓶颈：{'存在' if monitor.get('client_bottleneck_detected') else '无瓶颈'}</div>
      </div>
    </div>
    <div class="meta-grid">
      <div class="meta-item"><span class="k">验证模式：</span><span class="mono">{_esc(meta.get('tier', 'baseline'))}</span>（{_esc(mode_label)}）{f" · 预估 <span class='mono'>{_esc(est_tok)}</span>" if est_tok else ""}</div>
      <div class="meta-item"><span class="k">脱敏 Base URL：</span><span class="mono">{_esc(meta.get('base_url_masked'))}</span></div>
      <div class="meta-item"><span class="k">请求模型 / 回显版本：</span><span class="mono">{_esc(meta.get('model'))}</span> / <span class="mono">{_esc(profile.get('observed_model_echoes'))}</span></div>
      <div class="meta-item"><span class="k">三协议状态：</span>Chat {_badge_html((protocols.get('chat') or {}).get('status', ''))} · Responses {_badge_html((protocols.get('responses') or {}).get('status', ''))} · Messages {_badge_html((protocols.get('messages') or {}).get('status', ''))}</div>
    </div>
  </div>

  <!-- ===================================================================== -->
  <!-- 第一部分：供应商自测基线标准验收（对方要求 — 置顶）                        -->
  <!-- ===================================================================== -->
  <div class="part-banner">
    <h2>第一部分：供应商自测基线标准验收（对方要求）</h2>
    <p>严格对标《Kimi-K3.1-Pro 供应商自测基线标准》：4 项准出 Checklist、TTFT/TPOT 冷请求基线、70k Warm→30s→Probe 缓存验证、14 项功能兼容性（功能达标与兼容性对齐分列）与 arxivmath 效果基线。</p>
  </div>

  <div class="card">
    <h3>1.1 自测 Checklist 4 项准出关口</h3>
    <table class="data-table">
      <thead><tr><th>#</th><th>检查项</th><th>通过标准</th><th>判定</th><th>实测说明</th></tr></thead>
      <tbody>{"".join(checklist_rows)}</tbody>
    </table>
  </div>

  <div class="card">
    <h3>1.2 TTFT 分档冷请求基线达标对比 <span>{_badge_html('PASS' if ttft_tpot.get('ttft_passed') else ('NOT_RUN' if not ttft_tpot.get('executed') else 'FAIL'))}</span></h3>
    {_svg_ttft_bar_chart(ttft_tpot.get('buckets') or [])}
    <div style="margin-top:10px;">
      <table class="data-table">
        <thead><tr><th>输入区间</th><th>样本</th><th>原厂 avg</th><th>达标 avg (≤×1.3)</th><th>实测 avg</th><th>avg 偏差</th><th>原厂 P90</th><th>达标 P90 (≤×1.5)</th><th>实测 P90</th><th>结论</th></tr></thead>
        <tbody>{"".join(ttft_rows) if ttft_rows else '<tr><td colspan="10" style="text-align:center;color:#6b7280;">未执行 TTFT 分档自测（缺证据不计入通过）</td></tr>'}</tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h3>1.3 TPOT 基线达标对比 <span>{_badge_html('PASS' if tpot.get('passed') else ('NOT_RUN' if not tpot.get('executed') else 'FAIL'))}</span></h3>
    {_svg_tpot_bar_chart(tpot)}
    <div style="margin-top:10px;">
      <table class="data-table">
        <thead><tr><th>指标</th><th>原厂基线</th><th>达标线 (≤×1.3)</th><th>实测值</th><th>结论</th></tr></thead>
        <tbody>{tpot_rows if tpot_rows else '<tr><td colspan="5" style="text-align:center;color:#6b7280;">未执行 TPOT 采样</td></tr>'}</tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h3>1.4 缓存命中率与 TTL（70k Warm → 30s → Probe）实测核验 <span>{_badge_html('PASS' if cache_res.get('passed') else ('NOT_RUN' if not cache_res.get('executed') else 'FAIL'))}</span></h3>
    {f'''
    <div class="kpi-grid">
      <div class="kpi-box"><div class="kpi-label">实测命中率 (原厂 89.4% / 达标 ≥85%)</div><div class="kpi-val">{cache_res.get('hit_rate_pct') if cache_res.get('hit_rate_pct') is not None else '—'}%</div><div class="kpi-sub">vs 原厂差 {f"{cache_res['diff_vs_official_pct']:+.2f}%" if cache_res.get('diff_vs_official_pct') is not None else '—'}</div></div>
      <div class="kpi-box"><div class="kpi-label">TTL 间隔等待 (达标 ≥30s)</div><div class="kpi-val">{cache_res.get('wait_seconds')} s</div><div class="kpi-sub">cached={cache_res.get('probe_cached_tokens')} / prompt={cache_res.get('probe_prompt_tokens')}</div></div>
      <div class="kpi-box"><div class="kpi-label">Warm TTFT → Probe TTFT</div><div class="kpi-val">{_fmt_ms(cache_res.get('warm_ttft_ms'))} → {_fmt_ms(cache_res.get('probe_ttft_ms'))}</div><div class="kpi-sub">缓存加速 {cache_res.get('ttft_speedup_x') or '—'}x</div></div>
      <div class="kpi-box"><div class="kpi-label">Warm 写入计量</div><div class="kpi-val">{cache_res.get('warm_cache_write_tokens') if cache_res.get('warm_cache_write_tokens') is not None else '缺失'}</div><div class="kpi-sub">Warm prompt={cache_res.get('warm_prompt_tokens')}</div></div>
    </div>
    <div class="subtitle">{_esc(cache_res.get('reason'))}</div>
    ''' if cache_res.get('executed') else '<div class="empty-chart">未执行 70k Warm → 30s → Probe 缓存验证（缺证据不算通过）</div>'}
  </div>

  <div class="card-breakable">
    <h3>1.5 功能兼容性 14 项逐项验收结论（功能达标与兼容性对齐分列）</h3>
    <table class="data-table">
      <thead><tr><th>#</th><th>检查项</th><th>功能达标</th><th>兼容性对齐</th><th>Chat</th><th>Responses</th><th>Messages</th><th>统计与诊断说明</th></tr></thead>
      <tbody>{"".join(compat_rows)}</tbody>
    </table>
  </div>

  <div class="card">
    <h3>1.6 效果要求（arxivmath） <span>{_badge_html(arx.get('status', 'NOT_RUN'), arx.get('verdict_label', ''))}</span></h3>
    <table class="data-table">
      <thead><tr><th>评测集</th><th>原厂基线分</th><th>达标下限 (差异≤5%)</th><th>实测分数</th><th>偏差</th><th>说明</th></tr></thead>
      <tbody>
        <tr>
          <td class="fw600">arxivmath</td><td class="num">64.7959</td><td class="num">≥ 61.5561</td>
          <td class="num fw600">{f"{arx['score']:.4f}" if arx.get('score') is not None else '未执行'}</td>
          <td class="num">{f"{arx['diff_pct']:+.2f}%" if arx.get('diff_pct') is not None else '—'}</td>
          <td class="small-cell">{_esc(arx.get('reason'))}</td>
        </tr>
      </tbody>
    </table>
  </div>

  <!-- ===================================================================== -->
  <!-- 第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据 — 置后）  -->
  <!-- ===================================================================== -->
  <div class="part-banner part2">
    <h2>第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据）</h2>
    <p>{'覆盖整体性能 KPI、阶梯并发 SLA 有效利用率（Goodput）与屋顶拐点、yuanji-sla-benchmark 融合压测、92+ 项全维度缺陷复测明细、模型边界与版本缺陷画像及 knl-pc 零瓶颈监控证明。' if retest92_executed else '展示本次已执行的文档一核心兼容性用例明细、模型能力边界与版本缺陷画像及 knl-pc 零瓶颈监控证明；可选扩展模块（92 项复测 / 阶梯并发压测 / yuanji-sla-benchmark）按开关按需启用。'}</p>
  </div>

  {f'''
  <div class="info-callout">
    <strong>扩展模块开关说明（当前模式：<code>{_esc(meta.get('tier', 'baseline'))}</code> · 未开启可选模块不会导致文档一基线验收失败）：</strong>
    <ul>
      {"".join(f"<li><strong>{_esc(m['name'])}</strong>：本次未开启 → 开启参数：<code>{_esc(m['enable_flag'])}</code></li>" for m in disabled_ext)}
    </ul>
    <div style="margin-top:6px;">提示：如需一键验证全部内容（文档一基线 + 92 项完整复测 + 阶梯并发 SLA 压测），请追加 <code>--all</code>（或 <code>--tier full</code>）。</div>
  </div>''' if disabled_ext else ''}

  <div class="card">
    <h3>2.1 整体性能、KPI、并发利用率与屋顶分析</h3>
    {f'''
    <div class="kpi-grid">
      <div class="kpi-box"><div class="kpi-label">峰值原始输出吞吐</div><div class="kpi-val">{rf.get('peak_raw_output_tps', 0)} tok/s</div><div class="kpi-sub">全阶梯最高 Output TPS</div></div>
      <div class="kpi-box"><div class="kpi-label">峰值 SLA 有效 Goodput</div><div class="kpi-val">{rf.get('peak_sla_goodput_tps', 0)} tok/s</div><div class="kpi-sub">同时满足 TTFT &amp; TPOT 达标线</div></div>
      <div class="kpi-box"><div class="kpi-label">最佳 SLA 并发点</div><div class="kpi-val">c = {rf.get('optimal_concurrency', '—')}</div><div class="kpi-sub">SLA 有效吞吐最高点</div></div>
      <div class="kpi-box"><div class="kpi-label">并发拐点 / 屋顶</div><div class="kpi-val">{f"c = {rf['knee_concurrency']}" if rf.get('knee_concurrency') else '未触顶'}</div><div class="kpi-sub">成功率&lt;99% 或 SLA 利用率&lt;80%</div></div>
    </div>
    {_svg_stress_curve(stress_res)}
    <div style="margin-top:10px;">
      <table class="data-table">
        <thead><tr><th>并发</th><th>请求</th><th>成功率</th><th>429</th><th>5xx</th><th>输出TPS</th><th>总TPS</th><th>RPM</th><th>TTFT avg/P90</th><th>TPOT avg/P90</th><th>SLA利用率</th><th>Goodput</th><th>缓存命中</th></tr></thead>
        <tbody>{"".join(stress_rows)}</tbody>
      </table>
    </div>''' if stress_res.get('executed') else '<div class="empty-chart">本次运行未开启阶梯并发 SLA 压测（默认 baseline 仅验证文档一基线标准）。如需开启，请追加 <code>--with-stress</code>（默认 c=1,4,8）或 <code>--all</code>。</div>'}
    {yuanji_section}
  </div>

  {f'''
  <div class="card">
    <h3>2.2 92+ 项全维度缺陷复测概览（对标报告二）</h3>
    <div class="doc2-split">
      <div>
        <div class="kpi-grid" style="grid-template-columns: repeat(4, 1fr);">
          <div class="kpi-box"><div class="kpi-label">失败用例</div><div class="kpi-val" style="color:#dc2626;">{cnt_doc2.get('failed', 0)}</div></div>
          <div class="kpi-box"><div class="kpi-label">阻塞</div><div class="kpi-val" style="color:#7c3aed;">{cnt_doc2.get('blocked', 0)}</div></div>
          <div class="kpi-box"><div class="kpi-label">通过用例</div><div class="kpi-val" style="color:#15803d;">{cnt_doc2.get('passed', 0)}</div></div>
          <div class="kpi-box"><div class="kpi-label">跳过 / 观察</div><div class="kpi-val">{cnt_doc2.get('skipped', 0)} / {cnt_doc2.get('observed', 0)}</div></div>
        </div>
        <div class="tile-legend">
          <span><i style="background:#15803d;"></i>通过</span>
          <span><i style="background:#d97706;"></i>观察 / 容忍</span>
          <span><i style="background:#dc2626;"></i>失败</span>
          <span><i style="background:#7c3aed;"></i>阻塞</span>
          <span><i style="background:#cbd5e1;"></i>跳过</span>
        </div>
        <div class="tile-grid">{tiles_html}</div>
        <div class="subtitle" style="margin-top:10px;">上方色块对应 Doc 2 完整 92 项 Chat 套件；下方明细表包含全部 92 项 + {len(cases) - len(doc2_cases)} 项 Doc 1 扩展/Responses/Messages 用例。</div>
      </div>
      <div>
        {_svg_radar_11_dimensions(ev.get('dimensions_doc2') or [])}
      </div>
    </div>
  </div>''' if retest92_executed else f'''
  <div class="card">
    <h3>2.2 已执行 Doc 1 核心兼容性用例概览（92 项扩展复测未开启）</h3>
    {f"""
    <div class="kpi-grid" style="grid-template-columns: repeat(4, 1fr);">
      <div class="kpi-box"><div class="kpi-label">失败用例</div><div class="kpi-val" style="color:#dc2626;">{cnt_all.get('failed', 0)}</div></div>
      <div class="kpi-box"><div class="kpi-label">阻塞</div><div class="kpi-val" style="color:#7c3aed;">{cnt_all.get('blocked', 0)}</div></div>
      <div class="kpi-box"><div class="kpi-label">通过用例</div><div class="kpi-val" style="color:#15803d;">{cnt_all.get('passed', 0)}</div></div>
      <div class="kpi-box"><div class="kpi-label">跳过 / 观察</div><div class="kpi-val">{cnt_all.get('skipped', 0)} / {cnt_all.get('observed', 0)}</div></div>
    </div>
    <div class="tile-legend">
      <span><i style="background:#15803d;"></i>通过</span>
      <span><i style="background:#d97706;"></i>观察 / 容忍</span>
      <span><i style="background:#dc2626;"></i>失败</span>
      <span><i style="background:#7c3aed;"></i>阻塞</span>
      <span><i style="background:#cbd5e1;"></i>跳过</span>
    </div>
    <div class="tile-grid">{tiles_html}</div>
    <div class="subtitle" style="margin-top:10px;">上方色块对应本次已执行的 {len(cases)} 项 Doc 1 核心兼容性用例（已覆盖 14/14 项文档一要求）。如需执行 Doc 2 完整 92 项缺陷复测与 11 维度雷达图，请追加 <code>--with-retest92</code> 或 <code>--all</code>。</div>
    """ if cases else '<div class="empty-chart">本次模式未执行功能兼容性用例（可通过 <code>--tier baseline</code> / <code>--tier compat-only</code> / <code>--with-retest92</code> / <code>--all</code> 开启）。</div>'}
  </div>'''}

  <div class="card-breakable">
    <h3>{f"2.2.1 完整用例明细表（共 {len(cases)} 项：Doc 2 92 项 + Doc 1 扩展与三协议用例）" if retest92_executed else f"2.2.1 已执行 Doc 1 核心兼容性用例明细表（共 {len(cases)} 项）"}</h3>
    <table class="data-table">
      <thead><tr><th>ID</th><th>用例名称</th><th>协议</th><th>维度</th><th>等级</th><th>结果</th><th>HTTP</th><th>E2E</th><th>TTFT</th><th>TPOT</th><th>输出</th><th>诊断备注</th></tr></thead>
      <tbody>{"".join(case_rows) if case_rows else '<tr><td colspan="12" style="text-align:center;color:#6b7280;">本次模式未执行功能兼容性用例</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card-breakable">
    <h3>2.3 模型能力边界与版本缺陷画像</h3>
    <div class="kpi-grid">
      <div class="kpi-box"><div class="kpi-label">Model 回显一致性</div><div class="kpi-val">{'一致' if profile.get('model_echo_consistent') else '异常'}</div><div class="kpi-sub">{_esc(profile.get('observed_model_echoes'))}</div></div>
      <div class="kpi-box"><div class="kpi-label">常驻思考真实性</div><div class="kpi-val">{_esc(think_lbl)}</div><div class="kpi-sub">原生 reasoning_content</div></div>
      <div class="kpi-box"><div class="kpi-label">疑似静默忽略参数</div><div class="kpi-val">{profile.get('silent_param_ignore_count', 0)} 项</div><div class="kpi-sub">非法固定参数返回 200</div></div>
      <div class="kpi-box"><div class="kpi-label">缓存有效性核验</div><div class="kpi-val">{_esc(profile.get('cache_authenticity'))}</div><div class="kpi-sub">70k Warm → 30s → Probe</div></div>
    </div>
    <table class="data-table">
      <thead><tr><th>级别</th><th>类别</th><th>问题摘要</th><th>诊断详情</th><th>定位与修复建议</th></tr></thead>
      <tbody>{"".join(defect_rows)}</tbody>
    </table>
    <div class="subcard">
      <h4>已知历史协议差异参考表（按 Doc 1 规范：已知项仅解释对应范围，不豁免独立失败）</h4>
      <table class="data-table">
        <thead><tr><th>编号</th><th>协议</th><th>适用范围</th><th>说明</th></tr></thead>
        <tbody>{kd_rows}</tbody>
      </table>
    </div>
  </div>

  <div class="card-breakable">
    <h3>2.4 可观测性、脱敏复现证据与 knl-pc 监控证明</h3>
    <div class="subtitle" style="margin-bottom:10px;">追踪请求 ID 出现位置统计：<span class="mono">{_esc(ev.get('request_id_locations') or '未检测到')}</span> · 所有日志、JSON 与报告均已剥离 API Key、鉴权头及宿主机个人路径。</div>
    {_svg_host_monitor(monitor)}
    <div style="margin-top:10px;">{mon_table}</div>
    {f'''
    <div class="subcard">
      <h4>失败 / 阻塞用例脱敏复现摘要（前 {len(failed_samples)} 条）</h4>
      <table class="data-table">
        <thead><tr><th>ID</th><th>用例名称</th><th>HTTP</th><th>追踪 Request ID 位置</th><th>脱敏诊断</th></tr></thead>
        <tbody>{ev_rows}</tbody>
      </table>
    </div>''' if failed_samples else ''}
  </div>

</div>
</body>
</html>
"""


def find_chrome_binary() -> Optional[str]:
    for cand in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "google-chrome", "chromium"):
        found = shutil.which(cand) if not cand.startswith("/") else (cand if Path(cand).exists() else None)
        if found:
            return found
    return None


def render_pdf_from_html(html_path: Path, pdf_path: Path) -> Tuple[bool, str]:
    chrome = find_chrome_binary()
    if not chrome:
        return False, "未检测到 google-chrome / chromium，已保留 report.html"
    cmd = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        html_path.resolve().as_uri(),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 1024:
            return True, f"PDF 生成成功 ({pdf_path.stat().st_size:,} bytes via {chrome})"
        return False, f"Chrome PDF 渲染失败 (rc={proc.returncode}): {(proc.stderr or '')[:240]}"
    except Exception as exc:
        return False, f"Chrome PDF 渲染异常: {exc}"


def write_all_reports(run_data: Dict[str, Any], out_dir: Path, generate_pdf: bool = True) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "report.md"
    html_path = out_dir / "report.html"
    pdf_path = out_dir / "report.pdf"

    md_text = render_markdown(run_data)
    html_text = render_html(run_data)
    md_path.write_text(md_text, encoding="utf-8")
    html_path.write_text(html_text, encoding="utf-8")

    pdf_ok = False
    pdf_msg = "已跳过 PDF 生成"
    if generate_pdf:
        pdf_ok, pdf_msg = render_pdf_from_html(html_path, pdf_path)

    return {
        "report_md": str(md_path),
        "report_html": str(html_path),
        "report_pdf": str(pdf_path) if pdf_ok else None,
        "pdf_ok": pdf_ok,
        "pdf_message": pdf_msg,
    }
