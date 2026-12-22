---
name: kimi-api-check
description: 传入 Kimi K3.1 Pro 的 Base URL 与 API Key（及可选验证模式与模块开关），支持本机直接执行（verify）或同步至远端压测机 knl-pc 执行（remote-run）验收与主机监控。默认采用 --tier baseline 仅验证客户第一个文档《供应商自测基线标准》（4 项准出 Checklist、14 项核心兼容 44 用例、TTFT/TPOT 16k/64k/100k×10、70k Warm→30s→Probe 缓存）；同时支持 --all 一键全量（含 Doc 2 完整 92 项缺陷复测 + 阶梯并发 SLA 压测）以及 compat-only / perf-only / retest92 / smoke 和可组合开关（--with-retest92/--with-stress/--with-ttft/--with-cache/--yuanji-run），输出脱敏中文 Markdown / HTML / PDF 验收报告（严格遵循「对方要求在前、我方数据在后」）。
---

# Kimi K3.1 Pro API 综合验收与缺陷复测 Skill (`kimi-api-check`)

本 Skill 仓库根目录包含零外部依赖（纯 Python 3.12 标准库）的统一入口 `kimi_check.py`。

## 核心原则（执行前必读）

1. **支持本机直接执行与远端压测机执行两种方式**：
   - **本机直接执行（`verify`）**：直接在当前主机运行验证、主机资源监控并生成 `report.md` / `report.html` / `report.pdf`（支持随时本机直连验证）。
   - **远端执行（`remote-run`）**：按需同步代码到 `knl-pc:~/work/kimi-api-check`（或 `--host` 指定的其他 SSH 压测机），在远端执行验证、监控与 PDF 渲染，并将脱敏产物目录拉回本地 `runs/<run_id>/`。
2. **默认只验证客户第一个文档（`--tier baseline`）**：
   - 未显式指定 `--tier` 或 `--all` 时，默认仅跑《供应商自测基线标准》（三协议探活 + Doc 1 14 项核心兼容性 44 用例 + TTFT/TPOT 16k/64k/100k×10 + 70k 缓存 + 4 项 Checklist）；
   - **不跑** 92 项扩展复测、**不跑**阶梯并发压测、**不跑** `yuanji-sla-benchmark`，且未开启扩展模块绝不导致文档一基线验收失败。
   - 用户明确要求「全量验证 / 跑 92 项 / 跑压测」时，使用 `--all` 或对应的组合开关（`--with-retest92` / `--with-stress` / `--yuanji-run`）。
3. **安全与脱敏**：
   - API Key **仅允许通过环境变量 `KIMI_API_KEY` 传入**；`remote-run` 通过 SSH `stdin`（`--api-key-stdin`）将密钥仅送入远端内存，**不出现在远端 `ps` 参数、shell 历史、磁盘文件、日志、`run.json` 或报告中**。
   - 禁止把 Key 写入命令参数、仓库文件或聊天回复。
4. **严格验收判定铁律**：
   - 14 项功能兼容性分别给出「功能达标」与「兼容性对齐」两套结论；
   - **缺证据不算通过**：`arxivmath` 未提供时显式标「未执行（缺证据不算通过）」；未开放协议（404/405/501）显式标 `N/A`，不以其他协议替代；短样本不替代 1 小时超长任务验收；
   - 报告顺序固定为：**顶部执行总览 → 第一部分：供应商自测基线标准验收（对方要求，置顶） → 第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据，置后）**。

## 验证模式与 Token 消耗速查

| 模式 (`--tier`) | 快捷开关 | 覆盖范围 | 预估 Token |
|---|---|---|---|
| **`baseline`（默认）** | 无需参数 | 三协议探活 + Doc 1 核心 **44 用例**(覆盖全部 14 项) + TTFT/TPOT(16k/64k/100k×10) + 70k 缓存 + 4 项 Checklist | **~1.91M - 2.16M** |
| **`all`**（别名 `full`） | `--all` | Doc 1 基线 + Doc 2 完整 92 项 + 三协议扩展(**共 115 用例**) + TTFT/TPOT + 70k 缓存 + 阶梯并发 SLA 压测 (`1,4,8`) | **~2.00M - 2.29M** |
| **`compat-only`** | — | 三协议探活 + Doc 1 核心 **44 用例**(覆盖全部 14 项)，不跑 TTFT 与 70k 缓存（极省 Token） | **~15k - 25k** |
| **`perf-only`** | — | 三协议探活 + TTFT/TPOT(16k/64k/100k×10) + 70k 缓存（跳过功能用例） | **~1.90M - 2.13M** |
| **`retest92`** | — | 三协议探活 + Doc 2 完整 **92 项**缺陷与边界复测（不跑 TTFT/缓存/并发压测） | **~45k - 65k** |
| **`smoke`** | — | 三协议探活 + Doc 1 核心子集 **18 用例** + 快速 TTFT(16k/64k/100k×2) | **~359k - 408k** |

### 可组合模块开关（覆盖任意预设，自动透传至 `knl-pc`）

- `--all`：一键全量（Doc 1 基线 + 92 项复测 + 阶梯并发压测）
- `--with-retest92` / `--no-retest92`：开启 / 关闭 Doc 2 完整 92 项复测
- `--with-stress` / `--no-stress`：开启 / 关闭阶梯并发 SLA 压测（默认 `1,4,8`，配合 `--stress-concurrency` 自定义梯度）
- `--with-ttft` / `--no-ttft`：开启 / 关闭 TTFT/TPOT（配合 `--ttft-mode quick|full|skip`、`--ttft-samples N`）
- `--with-cache` / `--no-cache`（别名 `--skip-cache`）：开启 / 关闭 70k 缓存验证（配合 `--cache-wait N`）
- `--yuanji-run` / `--yuanji-summary <path>`：联合执行或事后融合 `yuanji-sla-benchmark` 压测

## 标准调用命令（拿到 Base URL + API Key 一句话触发）

### 1) 默认模式：仅验证客户文档一基线标准（`baseline` 默认，无需 `--tier`）

```bash
# 本机直接执行
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py verify \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro"

# 或在远端压测机 knl-pc 执行并拉回报告
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro"
```

### 2) 一键全量模式（文档一基线 + 92 项复测 + 阶梯并发 SLA 压测）

```bash
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro" \
  --all
```

### 3) 常用轻量 / 组合模式

```bash
# 仅跑 Doc 1 14 项核心兼容性（~15k-25k tokens，极省 token）
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" --tier compat-only

# 仅跑 Doc 1 性能与缓存（TTFT/TPOT + 70k 缓存）
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" --tier perf-only

# 仅跑报告二 92 项缺陷复测
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" --tier retest92

# 组合示例：文档一基线 + 自定义并发压测，不跑 92 项
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" --with-stress --stress-concurrency "1,4,8"
```

### 4) 融合已有 `yuanji-sla-benchmark` 结果并重新渲染报告

```bash
python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py report \
  runs/<run_id>/run.json \
  --yuanji-summary ~/work/yuanji-sla-benchmark/thvv/perf/results/_group_<ts>/perf_summary.json \
  --arxivmath-score 64.5
```

### 5) 零密钥端到端自测（验证 `baseline` 默认档与 `all` 全量档 × `passing`/`defect` 双模式）

```bash
python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py selftest --mode both --tier both
```

## 产物与汇报要求

每次 `remote-run` 完成后会在本地 `runs/<run_id>/` 生成：
- `report.md`（结构化中文 Markdown 报告）
- `report.html`（对标报告二视觉风格、内置 SVG 雷达图/柱状图/趋势图的离线单文件 HTML）
- `report.pdf`（由 `knl-pc` `/usr/bin/google-chrome` 无头渲染的高清 PDF）
- `run.json`（全量脱敏结构化数据，含 `meta.execution_plan` 与 `evaluation`）
- `events.jsonl`（脱敏实时执行流水日志，含启动时的执行方案与预估 Token）

向用户汇报时，必须包含：
1. **本次验证模式与总体准出结论**（`tier`、`overall_verdict`）及 **Checklist 4 项准出关口**明细；
2. **第一部分（对方基线）摘要**：TTFT 3/5 档实测 vs 达标线、TPOT 实测 vs 达标线、70k 缓存命中率与 TTL、14 项功能达标/兼容性对齐结果、`arxivmath` 状态；
3. **第二部分（我方扩展数据）摘要**：已开启的扩展结果（如 92 项通过率/11 维度短板、阶梯并发峰值吞吐与拐点）或未开启模块提示、P0/P1 缺陷清单、`knl-pc` 零瓶颈证明；
4. `report.pdf` / `report.html` / `report.md` / `run.json` 的本地可点击路径。
