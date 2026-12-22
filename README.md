# Kimi K3.1 Pro API 综合验收、92+ 项缺陷复测与 SLA 压测工具 (`kimi-api-check`)

面向 **Kimi K3.1 Pro** 供应商与第三方接入网关的生产级 API 自动化验收工具 + 标准 Agent Skill。

- **零外部依赖**：核心全量采用 **Python 3.12 标准库** 实现，无需安装 `httpx` / `requests` / `matplotlib` 等任何第三方 pip 包，在 `knl-pc` 及任意 Linux/macOS 主机开箱即用。
- **双模式执行与主机监控**：既支持 `verify` 在当前主机直接执行验收与监控，也支持 `remote-run` 一键同步至 `knl-pc`（或任意 SSH 压测机）远端执行、采样 `/proc` 主机资源监控（证明零客户端瓶颈）并拉回报告；API Key 仅通过环境变量 / SSH `stdin` 传入内存，绝不落盘、不进 `ps` 参数、不留日志。
- **双标准全覆盖**：
  - **第一部分（置顶 — 对方要求）**：完整落实《Kimi-K3.1-Pro 供应商自测基线标准》全部要求（4 项自测准出 Checklist、TTFT 5 档/快速 3 档冷请求、TPOT avg/P50/P90、70k Warm→30s→Probe 缓存命中率与 TTL、14 项功能达标与兼容性对齐分列验收、`arxivmath` 效果基线）。
  - **第二部分（置后 — 我方扩展数据）**：完整覆盖《92 项复测报告》全部 92 项 Chat 缺陷用例 + 23 项 Doc 1 扩展及 Responses/Messages 三协议用例（共 **115 项**）、阶梯并发 SLA 有效利用率（Goodput）与屋顶拐点压测、无缝融合 [`yuanji-sla-benchmark`](https://github.com/zhaozhang0924/yuanji-sla-benchmark) 压测数据、P0/P1/P2 模型版本缺陷与防降配画像、`knl-pc` 资源监控曲线。
- **企业级中文交付物**：每次运行自动产出脱敏 `run.json`、`events.jsonl`、`report.md`、离线单文件 `report.html`（含内联 SVG TTFT/TPOT 柱状图、11 维度雷达图、92 项状态色块矩阵、SLA 吞吐利用率曲线与主机监控图）及 Chrome Headless `report.pdf`。

---

## 快速开始

### 1. 默认模式：仅验证客户第一个文档（供应商自测基线标准，`--tier baseline` 默认）

无需传入 `--tier`，默认即严格验证《Kimi-K3.1-Pro 供应商自测基线标准》全部内容（三协议探活 + Doc 1 14 项核心兼容性 44 用例 + TTFT/TPOT 16k/64k/100k×10 + 70k Warm→30s→Probe 缓存 + 4 项 Checklist），**不跑** 92 项扩展复测、**不跑**阶梯并发压测、**不跑** `yuanji-sla-benchmark`：

```bash
# 本机直接执行
KIMI_API_KEY="sk-your-key" python3 kimi_check.py verify \
  --base-url "https://api.vendor.example.com" \
  --model "kimi-k3.1-pro"

# 或通过 SSH 同步至远端压测机（如 knl-pc）执行并拉回报告
KIMI_API_KEY="sk-your-key" python3 kimi_check.py remote-run \
  --base-url "https://api.vendor.example.com" \
  --model "kimi-k3.1-pro"
```

### 2. 一键全量模式（`--all` 或 `--tier all` / `--tier full`）

需要同时跑完 Doc 1 基线 + Doc 2 完整 92 项缺陷复测 + 三协议扩展（共 115 项）+ 内置阶梯并发 SLA 压测 (`c=1,4,8`) 时，直接追加 `--all`：

```bash
KIMI_API_KEY="sk-your-key" python3 kimi_check.py remote-run \
  --base-url "https://api.vendor.example.com" \
  --model "kimi-k3.1-pro" \
  --all
```

### 3. 多种验证方式对比（预设模式 `--tier`）

| 验证模式 (`--tier`) | 快捷开关 | 核心用例 | TTFT / TPOT | 70k 缓存 | 阶梯并发压测 | 预估 Token 消耗 | 适用场景 |
|---|---|---|---|---|---:|---|---|
| **`baseline`（默认）** | 不传参数 | Doc 1 核心 **44 项**（覆盖全部 14 项要求） | `quick` (16k/64k/100k ×10) | ✓ (30s) | ✗ | **~1.91M - 2.16M** | **日常默认：仅验证客户第一个文档全部要求** |
| **`all`**（别名 `full`） | `--all` | 全量 **115 项**（92 Doc2 + 23 扩展/三协议） | `quick` (16k/64k/100k ×10) | ✓ (30s) | ✓ (`1,4,8`) | **~2.00M - 2.29M** | 正式入场全量验收与深度能力边界评估 |
| **`compat-only`** | — | Doc 1 核心 **44 项**（覆盖全部 14 项要求） | ✗ | ✗ | ✗ | **~15k - 25k** | 极省 Token，快速核验 14 项协议/参数兼容性 |
| **`perf-only`** | — | 仅三协议连通探活（0 兼容用例） | `quick` (16k/64k/100k ×10) | ✓ (30s) | ✗ | **~1.90M - 2.13M** | 仅复测 Doc 1 延迟与 70k 前缀缓存达标线 |
| **`retest92`** | — | Doc 2 全部 **92 项** Chat 缺陷复测 | ✗ | ✗ | ✗ | **~45k - 65k** | 缺陷修复后精准回归 92 项边界与参数用例 |
| **`smoke`** | — | Doc 1 核心子集 **18 项** | `quick` (16k/64k/100k ×2) | ✗ | ✗ | **~359k - 408k** | 拿 Key 后 1~2 分钟快速冒烟连通与首字速度 |

### 4. 可组合模块开关（覆盖任意预设，`remote-run` 自动透传至 `knl-pc`）

任意预设均可与以下开关自由叠加，启动时会在 stdout 与 `events.jsonl` 打印完整解析方案（各模块 ON/OFF 与动态 Token 预估区间）：

| 开关参数 | 作用说明 | 典型组合示例 |
|---|---|---|
| `--all` | 快捷开启全量（Doc 1 基线 + 92 项复测 + 阶梯并发压测） | `--all --no-stress`（全量 115 项 + 性能缓存，跳过并发压测） |
| `--with-retest92` / `--no-retest92` | 单独开启 / 关闭 Doc 2 完整 92 项缺陷复测 | `--tier baseline --with-retest92` |
| `--with-stress` / `--no-stress` | 单独开启 / 关闭阶梯并发 SLA 压测（默认 `1,4,8`） | `--tier baseline --with-stress --stress-concurrency 1,4,8,16` |
| `--with-ttft` / `--no-ttft` | 单独开启 / 关闭 TTFT/TPOT（配合 `--ttft-mode quick\|full\|skip`、`--ttft-samples N`） | `--tier baseline --no-ttft` 或 `--tier baseline --ttft-mode full` |
| `--with-cache` / `--no-cache` | 单独开启 / 关闭 70k 缓存验证（`--skip-cache` 为兼容别名，配合 `--cache-wait N`） | `--tier compat-only --with-cache` |
| `--yuanji-run` / `--yuanji-summary` | 联合调用或事后融合 `knl-pc` 上的 `yuanji-sla-benchmark` 压测 | `--all --yuanji-run --arxivmath-score 64.2` |

### 5. 结合 `yuanji-sla-benchmark` 与 `arxivmath` 实测分

```bash
# 方式 A：全量验收期间联合触发 yuanji-sla-benchmark
KIMI_API_KEY="sk-your-key" python3 kimi_check.py remote-run \
  --base-url "https://api.vendor.example.com" \
  --model "kimi-k3.1-pro" \
  --all \
  --yuanji-run \
  --arxivmath-score 64.2

# 方式 B：事后合并已有 yuanji-sla-benchmark 的 perf_summary.json 并重绘报告
python3 kimi_check.py report runs/<run_id>/run.json \
  --yuanji-summary ~/work/yuanji-sla-benchmark/thvv/perf/results/_group_<ts>/perf_summary.json \
  --arxivmath-score 64.2
```

### 6. 零密钥本地/远端自测（内置 Mock Kimi K3.1 Pro 服务端）

```bash
# 默认同时验证 baseline（默认档）与 all（全量档）下的 passing & defect 双模式
python3 kimi_check.py selftest --mode both --tier both

# 运行完整单元测试
python3 -m unittest discover -s tests -v
```

---

## 对标基线指标总览

### TTFT 冷请求基线（`stream=true`, `max_tokens=256`, 每次唯一随机前缀防缓存命中）

| 输入长度区间 | 原厂基线 avg | 达标上限 avg (≤×1.3) | 原厂基线 P90 | 达标上限 P90 (≤×1.5) | 快速档 (`quick`) |
|---|---:|---:|---:|---:|:---:|
| `2k - 20k` (~16k) | 2,641 ms | ≤ 3,434 ms | 3,848 ms | ≤ 5,772 ms | ✓ |
| `20k - 50k` (~35k) | 3,910 ms | ≤ 5,083 ms | 6,218 ms | ≤ 9,327 ms | 全量档 |
| `50k - 80k` (~64k) | 5,775 ms | ≤ 7,508 ms | 8,115 ms | ≤ 12,173 ms | ✓ |
| `80k - 130k` (~100k) | 7,451 ms | ≤ 9,687 ms | 10,357 ms | ≤ 15,536 ms | ✓ |
| `130k+` (~140k) | 11,017 ms | ≤ 14,323 ms | 14,508 ms | ≤ 21,762 ms | 全量档 |

### TPOT、缓存与效果基线

- **TPOT**：avg 原厂 `25ms`（≤ `33ms`）、P50 原厂 `29ms`（≤ `38ms`）、P90 原厂 `35ms`（≤ `46ms`）
- **缓存**：70k Warm → 等待 `30s` → byte-exact Probe，原厂命中率 `89.4%`，达标 `≥ 85%`（与原厂差 ≤ 5%，Probe ≥ 80%），TTL `≥ 30s`
- **效果 (`arxivmath`)**：原厂 `64.7959`，达标 `≥ 61.5561`（差异 ≤ 5%）；未提供实测分时严格标注「未执行（缺证据不算通过）」

---

## 目录结构

```text
kimi-api-check/
├── SKILL.md                  # Agent Skill 标准定义
├── README.md                 # 中文使用文档
├── kimi_check.py             # CLI 可执行入口
├── kimi_api_check/
│   ├── baselines.py          # Doc 1 / Doc 2 基线常量与 14 项/11 维度规范
│   ├── media.py              # 纯 Python 合法 PNG 与 1702B H.264 MP4/SVG 生成器
│   ├── redaction.py          # API Key / 鉴权头 / 宿主机路径脱敏引擎
│   ├── http_client.py        # 纯标准库 HTTP + 三协议 SSE 流式客户端
│   ├── monitor.py            # Linux /proc 主机资源监控采样器（knl-pc）
│   ├── cases_doc2.py         # Doc 2 完整 92 项缺陷复测套件
│   ├── cases_protocols.py    # Doc 1 扩展 Chat + Responses + Messages 协议套件
│   ├── perf_cache.py         # 冷 TTFT/TPOT、70k 缓存与阶梯并发 SLA 压测引擎
│   ├── yuanji_bridge.py      # yuanji-sla-benchmark 联动与结果解析桥接
│   ├── evaluator.py          # 严格准出判定、14 项双结论与 P0/P1/P2 缺陷画像
│   ├── report.py             # Markdown / HTML(内联 SVG) / Chrome PDF 报告渲染器
│   ├── mock_server.py        # 内置三协议 Mock Kimi 服务端（passing / defect 双模式）
│   ├── remote.py             # knl-pc 同步、stdin 安全传密钥与产物拉回模块
│   └── cli.py                # 统一 CLI (remote-run / verify / report / selftest)
└── tests/
    └── test_kimi_api_check.py # 完整自动化单元测试
```

---

## 安全与脱敏说明

- 禁止通过 `--api-key` 命令行参数传入密钥，仅支持环境变量 `KIMI_API_KEY` 或 `--api-key-stdin`。
- `events.jsonl`、`run.json`、`report.md`、`report.html`、`report.pdf` 在落盘前均经过多层脱敏与泄漏自检，确保不残留 `Bearer`、`x-api-key`、`sk-*` 及宿主机个人路径信息。
