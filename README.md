# Kimi-K3.1-Pro 供应商自测基线标准 1:1 自动化验收工具 (`kimi-api-check`)

严格对照《**Kimi-K3.1-Pro 供应商自测基线标准**》六章要求打造的一体化 API 自测工具。零第三方依赖（纯 Python 标准库），支持自动联动 [`yuanji-bench`](https://github.com/zhaozhang0924/yuanji-sla-benchmark) 评测 `arxivmath` 数据集，最终生成的 `report.md`、`report.html`、`report.pdf` 与标准文档**每一章、每一项完全一一对应**，并在第七章附完整逐项检查详情。

---

## 报告结构与客户标准文档 1:1 对应关系

| 报告章节 | 对应客户标准文档 | 核心内容 |
|---|---|---|
| **一、效果要求** | 一、效果要求 | `arxivmath`（原厂 `64.7959`，必跑，差异 ≤ 5% 即 ≥ `61.5561`），支持 `--run-arxivmath` 自动调用 `yuanji-bench` 或 `--arxivmath-eval-dir` 融合已有评测目录 |
| **二、功能兼容性要求** | 二、功能兼容性要求（#1 ~ #14 + 版本差异与验收判定） | 严格覆盖 **#1 ~ #14** 全部检查项（53 项精选三协议用例），功能达标与兼容性对齐分列验收，未开放协议显式标 `N/A` |
| **三、TTFT 基线** | 三、TTFT 基线（按输入长度分档） | 完整展示全部 5 档（`2k-20k` / `20k-50k` / `50k-80k` / `80k-130k` / `130k+`），冷请求 `stream=true, max_tokens=256`，avg ≤×1.3 / P90 ≤×1.5 |
| **四、TPOT 基线** | 四、TPOT 基线 | `TPOT avg` (25ms → ≤33ms)、`TPOT P50` (29ms → ≤38ms)、`TPOT P90` (35ms → ≤46ms) |
| **五、缓存基线** | 五、缓存基线 + 缓存测试方法 | 70k Warm → 等待 30s → byte-exact Probe，命中率 vs `89.4%`（≥ 85% / Checklist 差 ≤ 5%），TTL ≥ 30s |
| **六、自测 Checklist** | 六、自测 Checklist（4 项） | 1. 基础连通、2. 调用和原厂行为完全保持一致、3. TTFT/TPOT 自测、4. 缓存验证 |
| **七、逐项检查详情** | 附录检查明细 | 7.1 `arxivmath` 评测明细 · 7.2 `#1 ~ #14` 逐项用例表与脱敏摘录 · 7.3 TTFT/TPOT 逐样本明细 · 7.4 缓存 Warm→Probe 明细 · 7.5 可观测性与环境记录 |

---

## 快速使用

### 1. 一步完成全套自测（自动调用 `yuanji-bench` 评测 `arxivmath` + 全部其余项）

```bash
KIMI_API_KEY="sk-your-key" python3 kimi_check.py verify \
  --base-url "https://opus.njsrd.com" \
  --model "kimi-k3.1-pro" \
  --run-arxivmath
```

### 2. 先用 `yuanji-bench` 单独跑 `arxivmath`，再跑其余全部项目并合并入同一份报告

```bash
# 第一步：调用 yuanji-bench 评测 arxivmath
yuanji-bench eval bench arxivmath \
  --url "https://opus.njsrd.com/v1/chat/completions" \
  --api-key "$KIMI_API_KEY" \
  --model "kimi-k3.1-pro"

# 第二步：执行 14 项功能兼容 + TTFT/TPOT + 70k 缓存 + Checklist，自动并入 arxivmath 结果
KIMI_API_KEY="$KIMI_API_KEY" python3 kimi_check.py verify \
  --base-url "https://opus.njsrd.com" \
  --model "kimi-k3.1-pro" \
  --arxivmath-eval-dir ~/work/yuanji-sla-benchmark/thvv/eval/results/<run_dir>
```

### 3. 常用档位 (`--tier`)

| 档位 | 说明 |
|---|---|
| `baseline`（默认） | 严格对应客户文档全部六章（14 项兼容 53 用例 + TTFT/TPOT 16k/64k/100k×10 + 70k 缓存 + 4 项 Checklist） |
| `full-ttft` | 同 `baseline`，但 TTFT 跑全 5 档（`2k-20k` ~ `130k+`） |
| `compat-only` | 仅跑三协议探活 + 二、功能兼容性 14 项（53 用例，极省 Token） |
| `perf-only` | 仅跑三～五、TTFT/TPOT 与 70k 缓存基线 |
| `smoke` | 快速冒烟（18 核心用例 + 2 样本 TTFT） |

### 4. 本地零密钥自测与单元测试

```bash
python3 kimi_check.py selftest --mode both
python3 -m unittest discover -s tests -v
```

---

## 安全与脱敏

- 禁止命令行明文传 `--api-key`，仅支持环境变量 `KIMI_API_KEY` 或 `--api-key-stdin`。
- 所有输出（`events.jsonl`、`run.json`、`report.md`、`report.html`、`report.pdf`）落盘前自动脱敏密钥、鉴权头与个人主机路径。
