---
name: kimi-api-check
description: 传入 Kimi K3.1 Pro 的 Base URL 与 API Key（及可选 Model / Tier / Protocols / Concurrency / arxivmath 分数），自动同步至远端压测机 knl-pc 执行供应商自测基线验收（4 项准出 Checklist、TTFT/TPOT 冷请求分档、70k Warm→30s→Probe 缓存、14 项功能与兼容性分列校验）、完整 92+ 项三协议缺陷复测、阶梯并发 SLA 利用率压测（并无缝融合 yuanji-sla-benchmark）与 knl-pc 主机资源监控，安全脱敏拉回中文 Markdown / HTML / PDF 验收报告（严格遵循「对方要求在前、我方数据在后」）。
---

# Kimi K3.1 Pro API 综合验收与缺陷复测 Skill (`kimi-api-check`)

本 Skill 仓库根目录包含零外部依赖（纯 Python 3.12 标准库）的统一入口 `kimi_check.py`。

## 核心铁律（执行前必读）

1. **所有真实 API 核验、压测与主机监控必须在远端 `knl-pc` 执行，严禁在本地控制机 (`m6`) 直接打压真实供应商接口。**
   - 始终优先使用 `remote-run` 子命令：自动同步代码到 `knl-pc:~/work/kimi-api-check`，在 `knl-pc` 上执行验证、采样主机监控并调用 `/usr/bin/google-chrome` 渲染 `report.pdf`，最后将脱敏产物目录拉回本地 `runs/<run_id>/`。
2. **安全与脱敏**：
   - API Key **仅允许通过环境变量 `KIMI_API_KEY` 传入**；`remote-run` 通过 SSH `stdin`（`--api-key-stdin`）将密钥仅送入远端内存，**不出现在远端 `ps` 参数、shell 历史、磁盘文件、日志、`run.json` 或报告中**。
   - 禁止把 Key 写入命令参数、仓库文件或聊天回复。
3. **严格验收判定铁律**：
   - 14 项功能兼容性分别给出「功能达标」与「兼容性对齐」两套结论；
   - **缺证据不算通过**：`arxivmath` 未提供时显式标「未执行（缺证据不算通过）」；未开放协议（404/405/501）显式标 `N/A`，不以其他协议替代；短样本不替代 1 小时超长任务验收；
   - 报告顺序固定为：**顶部执行总览 → 第一部分：供应商自测基线标准验收（对方要求，置顶） → 第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据（我方扩展数据，置后）**。

## 标准调用命令（拿到 Base URL + API Key 一句话触发）

### 1) 一键远端全量验收（推荐默认：`full` 档 = Doc 1 基线 + Doc 2 92 项 + 三协议扩展 + 阶梯 SLA 压测 + `knl-pc` 监控 + PDF）

```bash
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro" \
  --tier full
```

可选常用参数：
- `--protocols "auto"`（默认自动探活 `chat,responses,messages`；也可显式指定 `--protocols "chat"`）
- `--ttft-mode quick|full|skip`（默认 `quick` = Checklist 要求的 16k/64k/100k 各 10 次；`full` = 全部 5 档）
- `--ttft-samples 10` / `--cache-wait 30`
- `--stress-concurrency "1,4,8,16"` / `--stress-requests 12`
- `--arxivmath-score 64.2`（或 `--arxivmath-json <path>` 注入实测效果分）
- `--yuanji-run`（同时联动 `knl-pc:~/work/yuanji-sla-benchmark` 执行并融合压测）或 `--yuanji-summary <perf_summary.json>`
- `--header "X-Vendor-Channel: primary"`（附加自定义非鉴权头）
- `--chat-path` / `--responses-path` / `--messages-path`（供应商自定义路径）

### 2) 快速冒烟（1-2 分钟探活 + 核心用例）

```bash
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro" \
  --tier smoke
```

### 3) 仅跑 Doc 1 供应商自测基线（4 项 Checklist + 14 项兼容 + TTFT/TPOT + 70k 缓存）

```bash
KIMI_API_KEY="<API_KEY>" python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py remote-run \
  --base-url "<BASE_URL>" \
  --model "kimi-k3.1-pro" \
  --tier baseline
```

### 4) 融合已有 `yuanji-sla-benchmark` 结果并重新渲染报告

```bash
python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py report \
  runs/<run_id>/run.json \
  --yuanji-summary ~/work/yuanji-sla-benchmark/thvv/perf/results/_group_<ts>/perf_summary.json \
  --arxivmath-score 64.5
```

### 5) 零密钥端到端自测（内置 Mock 服务端，验证 passing 与 defect 双模式）

```bash
python3 /home/ubuntu/work/zhangzhao/work/kimi-api-check/kimi_check.py selftest --mode both
```

## 产物与汇报要求

每次 `remote-run` 完成后会在本地 `runs/<run_id>/` 生成：
- `report.md`（结构化中文 Markdown 报告）
- `report.html`（对标报告二视觉风格、内置 SVG 雷达图/柱状图/趋势图的离线单文件 HTML）
- `report.pdf`（由 `knl-pc` `/usr/bin/google-chrome` 无头渲染的高清 PDF）
- `run.json`（全量脱敏结构化数据，可直接被 Agent 编程解析）
- `events.jsonl`（脱敏实时执行流水日志）

向用户汇报时，必须包含：
1. **总体准出结论**（`overall_verdict`）及 **Checklist 4 项准出关口**明细；
2. **第一部分（对方基线）摘要**：TTFT 5/3 档实测 vs 达标线、TPOT 实测 vs 达标线、70k 缓存命中率与 TTL、14 项功能达标/兼容性对齐结果、`arxivmath` 状态；
3. **第二部分（我方扩展数据）摘要**：92 项复测通过率与 11 维度短板、阶梯并发峰值吞吐/SLA Goodput 利用率与拐点、P0/P1 缺陷清单（如 model 回显不一致、静默忽略固定参数、思考缺失、缓存失效）、`knl-pc` 零瓶颈证明；
4. `report.pdf` / `report.html` / `report.md` / `run.json` 的本地可点击路径。
